# app/api/v1/endpoints/payments.py

import hashlib
import hmac
import httpx
import secrets
import string
import uuid
from typing import List, Set, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, Header, BackgroundTasks, status, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_optional_current_user, require_roles
from app.core.tenant import require_tenant_id
from app.models.invoice import Invoice, InvoiceStatus
from app.models.payment import PaymentTransaction, PaymentReceipt, PaymentStatus, PaymentType
from app.models.pin import ResultPin
from app.models.school import School
from app.models.user import User, UserRole
from app.schemas.parent import BatchPaymentInitializeRequest
from app.schemas.payment import (
    PaymentInitializeRequest,
    PaymentInitializeResponse,
    PaymentReceiptResponse,
)
from app.services.pdf_service import PDFGeneratorService

router = APIRouter()
PROCESSED_REFERENCES: Set[str] = set()


def _verify_paystack_signature(raw_body: bytes, signature_header: str):
    computed_signature = hmac.new(
        settings.PAYSTACK_SECRET_KEY.encode("utf-8"),
        raw_body,
        hashlib.sha512
    ).hexdigest()
    if not hmac.compare_digest(computed_signature, signature_header):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Paystack security signature."
        )


def _validate_payment_threshold(school_settings: dict, attempted_amount: float, total_bill: float):
    """Validates that partial payments meet the school's dynamic minimum percentage threshold."""
    min_percentage = float(school_settings.get("minimum_payment_percentage", 100.0))
    allow_partial = school_settings.get("allow_partial_payments", True)

    if not allow_partial and attempted_amount < total_bill:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This school does not allow partial fee payments. Full payment (100%) is required."
        )

    minimum_allowed_naira = (min_percentage / 100.0) * total_bill
    if attempted_amount < minimum_allowed_naira:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Attempted payment of ₦{attempted_amount:,.2f} is below the school's "
                f"minimum threshold of {min_percentage}% (₦{minimum_allowed_naira:,.2f})."
            )
        )


# --- 1. Single Payment Initialization Endpoint ---
@router.post("/initialize", response_model=PaymentInitializeResponse)
async def initialize_payment(
    payload: PaymentInitializeRequest,
    request: Request,
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db)
):
    school = None

    if current_user and current_user.school_id:
        query = select(School).where(School.id == current_user.school_id)
        res = await db.execute(query)
        school = res.scalars().first()

    if not school:
        tenant_id = request.headers.get("X-Tenant-ID")
        if tenant_id:
            try:
                tenant_uuid = uuid.UUID(tenant_id)
                query = select(School).where(School.id == tenant_uuid)
            except ValueError:
                query = select(School).where(School.slug == tenant_id)
            res = await db.execute(query)
            school = res.scalars().first()

    if not school:
        raise HTTPException(status_code=404, detail="School portal context not found.")

    if not school.paystack_subaccount_code:
        raise HTTPException(status_code=400, detail="School payment subaccount is not configured.")

    school_settings = school.settings or {}

    # Check invoice and validate payment threshold
    if payload.payment_type in [PaymentType.SCHOOL_FEES, PaymentType.HOSTEL_FEE] and payload.invoice_id:
        inv_query = select(Invoice).where(Invoice.id == payload.invoice_id)
        inv_res = await db.execute(inv_query)
        invoice = inv_res.scalars().first()
        if invoice:
            _validate_payment_threshold(school_settings, payload.amount, invoice.balance_due)

    tier_level = getattr(school, "tier", 1)
    platform_markup_naira = 500.0 if tier_level == 1 else 1000.0
    total_amount_naira = payload.amount + platform_markup_naira

    reference = f"PAY-{uuid.uuid4().hex[:12].upper()}"

    paystack_payload = {
        "email": payload.payer_email,
        "amount": int(total_amount_naira * 100),
        "subaccount": school.paystack_subaccount_code,
        "transaction_charge": int(platform_markup_naira * 100),
        "bearer": "account",
        "reference": reference,
        "metadata": {
            "school_id": str(school.id),
            "payer_user_id": str(current_user.id) if current_user else None,
            "student_id": str(payload.student_id) if payload.student_id else None,
            "invoice_id": str(payload.invoice_id) if payload.invoice_id else None,
            "payment_type": payload.payment_type.value,
            "quantity": payload.quantity
        }
    }

    headers = {"Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}", "Content-Type": "application/json"}

    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            res = await client.post("https://api.paystack.co/transaction/initialize", json=paystack_payload, headers=headers)
            res_data = res.json()
        except Exception:
            raise HTTPException(status_code=500, detail="Failed to reach payment gateway. Please try again.")

    if not res_data.get("status"):
        raise HTTPException(status_code=400, detail=res_data.get("message", "Payment initialization failed."))

    transaction = PaymentTransaction(
        school_id=school.id,
        payer_user_id=current_user.id if current_user else None,
        student_id=payload.student_id,
        invoice_id=payload.invoice_id,
        reference=reference,
        paystack_access_code=res_data["data"]["access_code"],
        amount_total=total_amount_naira,
        amount_school=payload.amount,
        platform_fee=platform_markup_naira,
        payment_type=payload.payment_type,
        status=PaymentStatus.PENDING,
        payer_email=payload.payer_email,
        metadata_json=paystack_payload["metadata"]
    )
    db.add(transaction)
    await db.commit()

    return PaymentInitializeResponse(
        authorization_url=res_data["data"]["authorization_url"],
        access_code=res_data["data"]["access_code"],
        reference=reference,
        total_charged=total_amount_naira,
        platform_markup=platform_markup_naira
    )


# --- 2. One-Click Multi-Ward Batch Payment Initialization Endpoint ---
@router.post("/initialize-batch", response_model=PaymentInitializeResponse)
async def initialize_batch_parent_payment(
    payload: BatchPaymentInitializeRequest,
    tenant_id: uuid.UUID = Depends(require_tenant_id),
    current_user: User = Depends(require_roles([UserRole.PARENT])),
    db: AsyncSession = Depends(get_db)
):
    query = select(School).where(School.id == tenant_id)
    res = await db.execute(query)
    school = res.scalars().first()

    if not school or not school.paystack_subaccount_code:
        raise HTTPException(status_code=400, detail="School subaccount is not configured for online payments.")

    school_settings = school.settings or {}

    # Validate each invoice item against threshold rules
    for item in payload.invoices:
        inv_query = select(Invoice).where(Invoice.id == item.invoice_id)
        inv_res = await db.execute(inv_query)
        invoice = inv_res.scalars().first()
        total_due = invoice.balance_due if invoice else item.amount
        _validate_payment_threshold(school_settings, item.amount, total_due)

    base_school_total = sum(item.amount for item in payload.invoices)
    platform_markup_naira = 1000.0  # Flat Tier 2 Platform Markup for single batch checkout
    total_charged_naira = base_school_total + platform_markup_naira

    batch_ref = f"PAY-BATCH-{uuid.uuid4().hex[:10].upper()}"

    itemized_metadata = [
        {
            "student_id": str(item.student_id),
            "invoice_id": str(item.invoice_id),
            "title": item.title,
            "amount": item.amount
        }
        for item in payload.invoices
    ]

    paystack_payload = {
        "email": payload.payer_email,
        "amount": int(total_charged_naira * 100),
        "subaccount": school.paystack_subaccount_code,
        "transaction_charge": int(platform_markup_naira * 100),
        "bearer": "account",
        "reference": batch_ref,
        "metadata": {
            "school_id": str(school.id),
            "payer_user_id": str(current_user.id),
            "payment_type": PaymentType.BATCH_SCHOOL_FEES.value,
            "invoices": itemized_metadata
        }
    }

    headers = {"Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}", "Content-Type": "application/json"}

    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            res = await client.post("https://api.paystack.co/transaction/initialize", json=paystack_payload, headers=headers)
            res_data = res.json()
        except Exception:
            raise HTTPException(status_code=500, detail="Failed to reach payment gateway. Please try again.")

    if not res_data.get("status"):
        raise HTTPException(status_code=400, detail=res_data.get("message", "Batch payment initialization failed."))

    transaction = PaymentTransaction(
        school_id=school.id,
        payer_user_id=current_user.id,
        reference=batch_ref,
        batch_reference=batch_ref,
        paystack_access_code=res_data["data"]["access_code"],
        amount_total=total_charged_naira,
        amount_school=base_school_total,
        platform_fee=platform_markup_naira,
        payment_type=PaymentType.BATCH_SCHOOL_FEES,
        status=PaymentStatus.PENDING,
        payer_email=payload.payer_email,
        metadata_json=paystack_payload["metadata"]
    )
    db.add(transaction)
    await db.commit()

    return PaymentInitializeResponse(
        authorization_url=res_data["data"]["authorization_url"],
        access_code=res_data["data"]["access_code"],
        reference=batch_ref,
        total_charged=total_charged_naira,
        platform_markup=platform_markup_naira
    )


# --- 3. Asynchronous Webhook Settlement & Receipt Generation Engine ---
async def _process_payment_fulfillment(data: dict, db_factory):
    reference = data.get("reference")
    if not reference or reference in PROCESSED_REFERENCES:
        return

    PROCESSED_REFERENCES.add(reference)

    async for db in db_factory():
        query = select(PaymentTransaction).where(PaymentTransaction.reference == reference)
        res = await db.execute(query)
        tx = res.scalars().first()

        if not tx or tx.status == PaymentStatus.SUCCESS:
            return

        metadata = data.get("metadata", {})
        tx.status = PaymentStatus.SUCCESS
        tx.channel = data.get("channel")

        # Auto-Fulfill Scratch PIN Purchases
        if tx.payment_type == PaymentType.ONLINE_PIN:
            qty = metadata.get("quantity", 1)
            batch_no = f"ONL-{uuid.uuid4().hex[:6].upper()}"
            for _ in range(qty):
                code = ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(12))
                serial = f"SN-{''.join(secrets.choice(string.digits) for _ in range(10))}"

                pin = ResultPin(
                    school_id=tx.school_id,
                    pin_code=code,
                    serial_number=serial,
                    batch_number=batch_no,
                    max_uses=5,
                    times_used=0,
                    is_active=True
                )
                db.add(pin)

        # Handle One-Click Batch Multi-Ward Fee Settlement & Invoice Ledger Update
        if tx.payment_type == PaymentType.BATCH_SCHOOL_FEES:
            itemized_invoices = metadata.get("invoices", [])
            for inv in itemized_invoices:
                student_uuid = uuid.UUID(inv["student_id"]) if inv.get("student_id") else None
                invoice_uuid = uuid.UUID(inv["invoice_id"]) if inv.get("invoice_id") else None
                paid_amt = float(inv["amount"])

                # Update Ward's Persistent Invoice Ledger
                if invoice_uuid:
                    inv_q = select(Invoice).where(Invoice.id == invoice_uuid)
                    inv_res = await db.execute(inv_q)
                    invoice = inv_res.scalars().first()
                    if invoice:
                        invoice.amount_paid += paid_amt
                        invoice.status = InvoiceStatus.PAID if invoice.amount_paid >= invoice.total_amount else InvoiceStatus.PARTIALLY_PAID
                        db.add(invoice)

                # Issue Ward-Segregated Individual Receipt
                receipt_num = f"RCT-WARD-{''.join(secrets.choice(string.digits) for _ in range(6))}"
                ward_receipt = PaymentReceipt(
                    school_id=tx.school_id,
                    transaction_id=tx.id,
                    student_id=student_uuid,
                    receipt_number=receipt_num,
                    batch_reference=tx.reference,
                    payer_name=metadata.get("payer_name", tx.payer_email.split("@")[0]),
                    payer_email=tx.payer_email,
                    amount_paid=paid_amt,
                    items_summary={
                        "title": inv.get("title", "Term School Fees"),
                        "invoice_id": inv.get("invoice_id"),
                        "batch_reference": tx.reference,
                        "channel": tx.channel
                    }
                )
                db.add(ward_receipt)
        else:
            # Update Single Invoice Ledger
            if tx.invoice_id:
                inv_q = select(Invoice).where(Invoice.id == tx.invoice_id)
                inv_res = await db.execute(inv_q)
                invoice = inv_res.scalars().first()
                if invoice:
                    invoice.amount_paid += tx.amount_school
                    invoice.status = InvoiceStatus.PAID if invoice.amount_paid >= invoice.total_amount else InvoiceStatus.PARTIALLY_PAID
                    db.add(invoice)

            # Generate Standard Single Receipt
            receipt_num = f"RCT-{''.join(secrets.choice(string.digits) for _ in range(4))}{uuid.uuid4().hex[:4].upper()}"
            receipt = PaymentReceipt(
                school_id=tx.school_id,
                transaction_id=tx.id,
                student_id=tx.student_id,
                receipt_number=receipt_num,
                payer_name=metadata.get("payer_name", tx.payer_email.split("@")[0]),
                payer_email=tx.payer_email,
                amount_paid=tx.amount_total,
                items_summary={
                    "payment_type": tx.payment_type.value,
                    "amount_school": tx.amount_school,
                    "platform_fee": tx.platform_fee,
                    "reference": tx.reference,
                    "channel": tx.channel
                }
            )
            db.add(receipt)

        await db.commit()
        break


# --- 4. Webhook Receiver Endpoint ---
@router.post("/webhook", status_code=status.HTTP_200_OK)
async def paystack_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_paystack_signature: str = Header(None)
):
    if not x_paystack_signature:
        raise HTTPException(status_code=400, detail="Missing signature header.")

    raw_body = await request.body()
    _verify_paystack_signature(raw_body, x_paystack_signature)

    payload = await request.json()
    if payload.get("event") == "charge.success":
        background_tasks.add_task(_process_payment_fulfillment, payload["data"], get_db)

    return {"status": "success", "message": "Webhook processed"}


# --- 5. Download Official PDF Payment Receipt ---
@router.get("/receipts/{reference}/pdf")
async def download_payment_receipt_pdf(
    reference: str,
    db: AsyncSession = Depends(get_db)
):
    query = (
        select(PaymentTransaction, School)
        .join(School, PaymentTransaction.school_id == School.id)
        .where(PaymentTransaction.reference == reference)
    )
    res = await db.execute(query)
    row = res.first()

    if not row:
        raise HTTPException(status_code=404, detail="Payment transaction reference not found.")

    tx, school = row

    if tx.status != PaymentStatus.SUCCESS:
        raise HTTPException(status_code=400, detail="Receipts can only be generated for successful transactions.")

    receipt_query = select(PaymentReceipt).where(PaymentReceipt.transaction_id == tx.id)
    receipt_res = await db.execute(receipt_query)
    receipts = receipt_res.scalars().all()
    receipt = receipts[0] if receipts else None

    receipt_num = receipt.receipt_number if receipt else f"RCT-{tx.reference[-6:]}"
    payer_name = receipt.payer_name if receipt else tx.payer_email.split("@")[0]

    pdf_bytes = PDFGeneratorService.generate_payment_receipt_pdf(
        school_name=school.name,
        receipt_number=receipt_num,
        reference=tx.reference,
        payer_name=payer_name,
        payer_email=tx.payer_email,
        amount_total=tx.amount_total,
        amount_school=tx.amount_school,
        platform_fee=tx.platform_fee,
        payment_type=tx.payment_type.value,
        channel=tx.channel or "Online",
        created_at=tx.created_at,
        branding=school.branding or {}
    )

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"attachment; filename=Receipt-{receipt_num}.pdf"
        }
    )