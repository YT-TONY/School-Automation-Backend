# app/api/v1/endpoints/payments.py

import hashlib
import hmac
import json
import secrets
import string
import uuid
from collections import defaultdict
from typing import Dict, Optional

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_optional_current_user, require_roles
from app.core.tenant import require_tenant_id
from app.models.invoice import Invoice, InvoiceStatus
from app.models.payment import PaymentReceipt, PaymentStatus, PaymentTransaction, PaymentType
from app.models.pin import ResultPin
from app.models.school import School, SettlementMode
from app.models.student import Student
from app.models.user import User, UserRole
from app.schemas.parent import BatchPaymentInitializeRequest
from app.schemas.payment import (
    PaymentInitializeRequest,
    PaymentInitializeResponse,
)
from app.services.pdf_service import PDFGeneratorService

router = APIRouter()


def _verify_paystack_signature(raw_body: bytes, signature_header: str):
    computed_signature = hmac.new(
        settings.PAYSTACK_SECRET_KEY.encode("utf-8"),
        raw_body,
        hashlib.sha512,
    ).hexdigest()
    if not hmac.compare_digest(computed_signature, signature_header):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Paystack security signature.",
        )


def _validate_payment_threshold(school_settings: dict, attempted_amount: float, total_bill: float):
    """Validates that partial payments meet the campus's dynamic minimum percentage threshold."""
    min_percentage = float(school_settings.get("minimum_payment_percentage", 100.0))
    allow_partial = school_settings.get("allow_partial_payments", True)

    if not allow_partial and attempted_amount < total_bill:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This campus does not allow partial fee payments. Full payment (100%) is required.",
        )

    minimum_allowed_naira = (min_percentage / 100.0) * total_bill
    if attempted_amount < minimum_allowed_naira:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Attempted payment of ₦{attempted_amount:,.2f} is below the campus's "
                f"minimum threshold of {min_percentage}% (₦{minimum_allowed_naira:,.2f})."
            ),
        )


def _resolve_branch_subaccount(branch: School) -> Optional[str]:
    """Resolves Paystack subaccount based on SchoolGroup settlement mode or branch override."""
    group = branch.school_group
    if group and group.settlement_mode == SettlementMode.GROUP_CENTRAL_ACCOUNT:
        return group.paystack_subaccount_code or branch.paystack_subaccount_code
    return branch.paystack_subaccount_code or (group.paystack_subaccount_code if group else None)


async def _post_to_paystack(request: Request, paystack_payload: dict) -> dict:
    """Reuses the global pooled HTTP client from lifespan, with a safe fallback for isolated tests."""
    headers = {
        "Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}",
        "Content-Type": "application/json",
    }
    shared_client: Optional[httpx.AsyncClient] = getattr(request.app.state, "http_client", None)

    try:
        if shared_client is not None:
            res = await shared_client.post(
                "https://api.paystack.co/transaction/initialize",
                json=paystack_payload,
                headers=headers,
            )
            return res.json()

        async with httpx.AsyncClient(timeout=10.0) as client:
            res = await client.post(
                "https://api.paystack.co/transaction/initialize",
                json=paystack_payload,
                headers=headers,
            )
            return res.json()
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to reach payment gateway. Please try again.")


# --- 1. Single Payment Initialization Endpoint ---
@router.post("/initialize", response_model=PaymentInitializeResponse)
async def initialize_payment(
    payload: PaymentInitializeRequest,
    request: Request,
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
):
    school = None

    if current_user and current_user.school_id:
        query = select(School).options(selectinload(School.school_group)).where(School.id == current_user.school_id)
        res = await db.execute(query)
        school = res.scalars().first()

    if not school:
        tenant_id = request.headers.get("X-Tenant-ID")
        if tenant_id:
            try:
                tenant_uuid = uuid.UUID(tenant_id)
                query = select(School).options(selectinload(School.school_group)).where(School.id == tenant_uuid)
            except ValueError:
                query = select(School).options(selectinload(School.school_group)).where(School.slug == tenant_id)
            res = await db.execute(query)
            school = res.scalars().first()

    if not school:
        raise HTTPException(status_code=404, detail="Campus portal context not found.")

    target_subaccount = _resolve_branch_subaccount(school)
    if not target_subaccount:
        raise HTTPException(status_code=400, detail="Campus payment subaccount is not configured.")

    school_settings = school.settings or {}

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
        "subaccount": target_subaccount,
        "transaction_charge": int(platform_markup_naira * 100),
        "bearer": "account",
        "reference": reference,
        "metadata": {
            "school_id": str(school.id),
            "branch_name": school.branch_name,
            "payer_user_id": str(current_user.id) if current_user else None,
            "student_id": str(payload.student_id) if payload.student_id else None,
            "invoice_id": str(payload.invoice_id) if payload.invoice_id else None,
            "payment_type": payload.payment_type.value,
            "quantity": payload.quantity,
        },
    }

    res_data = await _post_to_paystack(request, paystack_payload)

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
        metadata_json=paystack_payload["metadata"],
    )
    db.add(transaction)
    await db.commit()

    return PaymentInitializeResponse(
        authorization_url=res_data["data"]["authorization_url"],
        access_code=res_data["data"]["access_code"],
        reference=reference,
        total_charged=total_amount_naira,
        platform_markup=platform_markup_naira,
    )


# --- 2. One-Click Multi-Ward Batch Payment Initialization (Same-Branch & Cross-Branch) ---
@router.post("/initialize-batch", response_model=PaymentInitializeResponse)
async def initialize_batch_parent_payment(
    payload: BatchPaymentInitializeRequest,
    request: Request,
    tenant_id: uuid.UUID = Depends(require_tenant_id),
    current_user: User = Depends(require_roles([UserRole.PARENT])),
    db: AsyncSession = Depends(get_db),
):
    query = select(School).options(selectinload(School.school_group)).where(School.id == tenant_id)
    res = await db.execute(query)
    active_school = res.scalars().first()

    if not active_school:
        raise HTTPException(status_code=404, detail="Campus portal context not found.")

    # Load all campuses in the parent's school group to support cross-branch ward batches
    group_id = current_user.school_group_id or active_school.school_group_id
    branch_map: Dict[uuid.UUID, School] = {active_school.id: active_school}
    if group_id:
        branches_res = await db.execute(
            select(School).options(selectinload(School.school_group)).where(School.school_group_id == group_id)
        )
        for b in branches_res.scalars().all():
            branch_map[b.id] = b

    itemized_metadata = []
    subaccount_shares_kobo: Dict[str, int] = defaultdict(int)

    for item in payload.invoices:
        inv_query = select(Invoice).where(
            Invoice.id == item.invoice_id,
            Invoice.school_id.in_(list(branch_map.keys())),
        )
        inv_res = await db.execute(inv_query)
        invoice = inv_res.scalars().first()

        # Determine the exact campus for this ward/invoice
        ward_branch = active_school
        if invoice and invoice.school_id in branch_map:
            ward_branch = branch_map[invoice.school_id]
        else:
            st_res = await db.execute(
                select(Student.school_id).where(
                    Student.id == item.student_id,
                    Student.school_id.in_(list(branch_map.keys())),
                )
            )
            st_school_id = st_res.scalars().first()
            if st_school_id and st_school_id in branch_map:
                ward_branch = branch_map[st_school_id]

        branch_subaccount = _resolve_branch_subaccount(ward_branch)
        if not branch_subaccount:
            raise HTTPException(
                status_code=400,
                detail=f"{ward_branch.full_branch_title} does not have a payment subaccount configured.",
            )

        total_due = invoice.balance_due if invoice else item.amount
        _validate_payment_threshold(ward_branch.settings or {}, item.amount, total_due)

        subaccount_shares_kobo[branch_subaccount] += int(round(item.amount * 100))
        itemized_metadata.append(
            {
                "branch_id": str(ward_branch.id),
                "branch_name": ward_branch.branch_name,
                "student_id": str(item.student_id),
                "invoice_id": str(item.invoice_id),
                "title": item.title,
                "amount": item.amount,
            }
        )

    base_school_total = sum(item.amount for item in payload.invoices)
    platform_markup_naira = 1000.0
    total_charged_naira = base_school_total + platform_markup_naira

    batch_ref = f"PAY-BATCH-{uuid.uuid4().hex[:10].upper()}"

    paystack_payload: dict = {
        "email": payload.payer_email,
        "amount": int(round(total_charged_naira * 100)),
        "reference": batch_ref,
        "metadata": {
            "school_id": str(active_school.id),
            "school_group_id": str(group_id) if group_id else None,
            "payer_user_id": str(current_user.id),
            "payment_type": PaymentType.BATCH_SCHOOL_FEES.value,
            "invoices": itemized_metadata,
        },
    }

    # Single subaccount when all wards settle to one campus/central account; dynamic split across multiple campuses
    if len(subaccount_shares_kobo) == 1:
        sole_subaccount = next(iter(subaccount_shares_kobo.keys()))
        paystack_payload["subaccount"] = sole_subaccount
        paystack_payload["transaction_charge"] = int(round(platform_markup_naira * 100))
        paystack_payload["bearer"] = "account"
    else:
        paystack_payload["split"] = {
            "type": "flat",
            "bearer_type": "account",
            "subaccounts": [
                {"subaccount": sub_code, "share": share_kobo}
                for sub_code, share_kobo in subaccount_shares_kobo.items()
            ],
        }

    res_data = await _post_to_paystack(request, paystack_payload)

    if not res_data.get("status"):
        raise HTTPException(status_code=400, detail=res_data.get("message", "Batch payment initialization failed."))

    transaction = PaymentTransaction(
        school_id=active_school.id,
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
        metadata_json=paystack_payload["metadata"],
    )
    db.add(transaction)
    await db.commit()

    return PaymentInitializeResponse(
        authorization_url=res_data["data"]["authorization_url"],
        access_code=res_data["data"]["access_code"],
        reference=batch_ref,
        total_charged=total_charged_naira,
        platform_markup=platform_markup_naira,
    )


# --- 3. Row-Locked Atomic Webhook Settlement & Receipt Generation Engine ---
async def _process_payment_fulfillment(data: dict, db: AsyncSession):
    reference = data.get("reference")
    if not reference:
        return

    # Exclusive PostgreSQL row lock blocks concurrent webhook retries until this transaction commits
    query = (
        select(PaymentTransaction)
        .where(PaymentTransaction.reference == reference)
        .with_for_update()
    )
    res = await db.execute(query)
    tx = res.scalars().first()

    # Idempotency guard: if already settled by an earlier worker, exit immediately
    if not tx or tx.status == PaymentStatus.SUCCESS:
        return

    raw_metadata = data.get("metadata")
    if isinstance(raw_metadata, str):
        try:
            raw_metadata = json.loads(raw_metadata)
        except json.JSONDecodeError:
            raw_metadata = {}
    metadata = raw_metadata or tx.metadata_json or {}

    tx.status = PaymentStatus.SUCCESS
    tx.channel = data.get("channel")

    # Auto-Fulfill Scratch PIN Purchases
    if tx.payment_type == PaymentType.ONLINE_PIN:
        qty = int(metadata.get("quantity", 1))
        batch_no = f"ONL-{uuid.uuid4().hex[:6].upper()}"
        for _ in range(qty):
            code = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(12))
            serial = f"SN-{''.join(secrets.choice(string.digits) for _ in range(10))}"

            db.add(
                ResultPin(
                    school_id=tx.school_id,
                    pin_code=code,
                    serial_number=serial,
                    batch_number=batch_no,
                    max_uses=5,
                    times_used=0,
                    is_active=True,
                )
            )

    # Handle One-Click Batch Multi-Ward Fee Settlement & Branch-Attributed Receipt Generation
    if tx.payment_type == PaymentType.BATCH_SCHOOL_FEES:
        itemized_invoices = metadata.get("invoices", [])
        for inv in itemized_invoices:
            student_uuid = uuid.UUID(inv["student_id"]) if inv.get("student_id") else None
            invoice_uuid = uuid.UUID(inv["invoice_id"]) if inv.get("invoice_id") else None
            paid_amt = float(inv["amount"])
            receipt_school_id = uuid.UUID(inv["branch_id"]) if inv.get("branch_id") else tx.school_id

            if invoice_uuid:
                inv_q = select(Invoice).where(Invoice.id == invoice_uuid).with_for_update()
                inv_res = await db.execute(inv_q)
                invoice = inv_res.scalars().first()
                if invoice:
                    receipt_school_id = invoice.school_id
                    invoice.amount_paid += paid_amt
                    invoice.status = (
                        InvoiceStatus.PAID
                        if invoice.amount_paid >= invoice.total_amount
                        else InvoiceStatus.PARTIALLY_PAID
                    )

            receipt_num = f"RCT-WARD-{''.join(secrets.choice(string.digits) for _ in range(6))}"
            db.add(
                PaymentReceipt(
                    school_id=receipt_school_id,
                    transaction_id=tx.id,
                    student_id=student_uuid,
                    receipt_number=receipt_num,
                    batch_reference=tx.reference,
                    payer_name=metadata.get("payer_name", tx.payer_email.split("@")[0]),
                    payer_email=tx.payer_email,
                    amount_paid=paid_amt,
                    items_summary={
                        "title": inv.get("title", "Term School Fees"),
                        "branch_name": inv.get("branch_name"),
                        "invoice_id": inv.get("invoice_id"),
                        "batch_reference": tx.reference,
                        "channel": tx.channel,
                    },
                )
            )
    else:
        if tx.invoice_id:
            inv_q = select(Invoice).where(Invoice.id == tx.invoice_id).with_for_update()
            inv_res = await db.execute(inv_q)
            invoice = inv_res.scalars().first()
            if invoice:
                invoice.amount_paid += tx.amount_school
                invoice.status = (
                    InvoiceStatus.PAID
                    if invoice.amount_paid >= invoice.total_amount
                    else InvoiceStatus.PARTIALLY_PAID
                )

        receipt_num = f"RCT-{''.join(secrets.choice(string.digits) for _ in range(4))}{uuid.uuid4().hex[:4].upper()}"
        db.add(
            PaymentReceipt(
                school_id=tx.school_id,
                transaction_id=tx.id,
                student_id=tx.student_id,
                receipt_number=receipt_num,
                payer_name=metadata.get("payer_name", tx.payer_email.split("@")[0]),
                payer_email=tx.payer_email,
                amount_paid=tx.amount_total,
                items_summary={
                    "payment_type": tx.payment_type.value,
                    "branch_name": metadata.get("branch_name"),
                    "amount_school": tx.amount_school,
                    "platform_fee": tx.platform_fee,
                    "reference": tx.reference,
                    "channel": tx.channel,
                },
            )
        )

    await db.commit()


# --- 4. Durable Webhook Receiver Endpoint ---
@router.post("/webhook", status_code=status.HTTP_200_OK)
async def paystack_webhook(
    request: Request,
    x_paystack_signature: str = Header(None),
    db: AsyncSession = Depends(get_db),
):
    if not x_paystack_signature:
        raise HTTPException(status_code=400, detail="Missing signature header.")

    raw_body = await request.body()
    _verify_paystack_signature(raw_body, x_paystack_signature)

    payload = await request.json()
    if payload.get("event") == "charge.success":
        await _process_payment_fulfillment(payload["data"], db)

    return {"status": "success", "message": "Webhook processed"}


# --- 5. Download Official PDF Payment Receipt ---
@router.get("/receipts/{reference}/pdf")
async def download_payment_receipt_pdf(
    reference: str,
    db: AsyncSession = Depends(get_db),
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
        school_name=school.full_branch_title,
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
        branding=school.branding or {},
    )

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename=Receipt-{receipt_num}.pdf"},
    )