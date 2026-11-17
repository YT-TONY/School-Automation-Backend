import asyncio
import hashlib
import hmac
import json
import uuid
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.future import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.security import get_password_hash
from app.main import app
from app.models.academic import ClassArm, Subject
from app.models.audit import ResultStatusAudit
from app.models.fee import FeeItem
from app.models.invoice import Invoice, InvoiceStatus
from app.models.parent import ParentStudentLink
from app.models.payment import PaymentReceipt, PaymentTransaction
from app.models.pin import ResultPin
from app.models.result import Result
from app.models.school import School
from app.models.student import Student
from app.models.user import User, UserRole


def _sign_paystack_payload(body_bytes: bytes) -> str:
    return hmac.new(
        settings.PAYSTACK_SECRET_KEY.encode("utf-8"),
        body_bytes,
        hashlib.sha512,
    ).hexdigest()


@pytest.mark.asyncio
async def test_full_system_diagnostics_and_concurrency():
    run_tag = uuid.uuid4().hex[:6]
    created_user_ids = []
    created_student_ids = []
    created_invoice_ids = []
    created_tx_refs = []
    created_pin_codes = []
    created_class_id = None
    created_subject_id = None
    created_fee_id = None

    # 0. Ensure seed accounts exist if running on an unseeded DB; otherwise use existing DB accounts
    async with AsyncSessionLocal() as db:
        sa_res = await db.execute(select(User).where(User.email == "superadmin@platform.com"))
        superadmin = sa_res.scalars().first()
        if not superadmin:
            superadmin = User(
                email="superadmin@platform.com",
                hashed_password=get_password_hash("SuperAdmin123!"),
                full_name="Platform Super Admin",
                role=UserRole.SUPER_ADMIN,
                is_active=True,
            )
            db.add(superadmin)
            await db.flush()

        adm_res = await db.execute(select(User).where(User.email == "admin@stgregory.edu.ng"))
        school_admin = adm_res.scalars().first()
        if not school_admin:
            school = School(
                name="St. Gregory's College",
                slug="stgregory",
                subdomain="stgregory",
                tier=1,
                paystack_subaccount_code="ACCT_stgregory_test",
                settings={
                    "minimum_payment_percentage": 50,
                    "result_release_fee_threshold": 100,
                    "current_session": "2025/2026",
                    "current_term": "First Term",
                },
            )
            db.add(school)
            await db.flush()
            school_admin = User(
                school_id=school.id,
                email="admin@stgregory.edu.ng",
                hashed_password=get_password_hash("SecurePassword123!"),
                full_name="St. Gregory Admin",
                role=UserRole.SCHOOL_ADMIN,
                is_active=True,
            )
            db.add(school_admin)
            await db.flush()
        else:
            sc_res = await db.execute(select(School).where(School.id == school_admin.school_id))
            school = sc_res.scalars().first()
            if not school.paystack_subaccount_code:
                school.paystack_subaccount_code = "ACCT_stgregory_test"
            school.settings = {
                **(school.settings or {}),
                "minimum_payment_percentage": 50,
                "result_release_fee_threshold": 100,
            }

        await db.commit()
        tenant_id = str(school.id)

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # =========================================================================
            # STAGE 1: AUTHENTICATION & TENANT ISOLATION DIAGNOSTICS
            # =========================================================================
            sa_login = await client.post(
                "/api/v1/auth/login",
                data={"username": "superadmin@platform.com", "password": "SuperAdmin123!"},
            )
            assert sa_login.status_code == 200, f"SuperAdmin login failed: {sa_login.text}"
            sa_token = sa_login.json()["access_token"]
            sa_headers = {"Authorization": f"Bearer {sa_token}"}

            adm_login = await client.post(
                "/api/v1/auth/login",
                headers={"X-Tenant-ID": tenant_id},
                data={"username": "admin@stgregory.edu.ng", "password": "SecurePassword123!"},
            )
            assert adm_login.status_code == 200, f"School Admin login failed: {adm_login.text}"
            adm_token = adm_login.json()["access_token"]
            adm_headers = {"Authorization": f"Bearer {adm_token}", "X-Tenant-ID": tenant_id}

            # Cross-tenant portal lock test
            wrong_tenant_login = await client.post(
                "/api/v1/auth/login",
                headers={"X-Tenant-ID": str(uuid.uuid4())},
                data={"username": "admin@stgregory.edu.ng", "password": "SecurePassword123!"},
            )
            assert wrong_tenant_login.status_code == 401, "Cross-tenant login should be rejected!"

            # =========================================================================
            # STAGE 2: TIER UPGRADE & ROLE / PERMISSION UPGRADING
            # =========================================================================
            tier_up = await client.patch(
                f"/api/v1/admin/schools/{tenant_id}/tier?tier=2",
                headers=sa_headers,
            )
            assert tier_up.status_code == 200
            assert tier_up.json()["updated_tier"] == 2

            # Create staff & parent accounts
            staff_specs = [
                ("teacher", f"teacher.{run_tag}@stgregory.edu.ng", "TEACHER"),
                ("vp", f"vp.{run_tag}@stgregory.edu.ng", "VICE_PRINCIPAL_ACADEMIC"),
                ("bursar", f"bursar.{run_tag}@stgregory.edu.ng", "BURSAR"),
                ("parent", f"parent.{run_tag}@gmail.com", "PARENT"),
            ]
            tokens = {}
            user_ids = {}

            for key, email, role in staff_specs:
                res = await client.post(
                    "/api/v1/users/",
                    headers=adm_headers,
                    json={
                        "email": email,
                        "password": "TestUser123!",
                        "full_name": f"Diag {key.upper()}",
                        "phone_number": "08012345678",
                        "role": role,
                    },
                )
                assert res.status_code == 201, f"Failed creating {role}: {res.text}"
                uid = res.json()["id"]
                user_ids[key] = uid
                created_user_ids.append(uuid.UUID(uid))

            # Upgrade TEACHER -> FORM_TEACHER + grant Exam Officer & Class Teacher toggles
            role_upgrade = await client.patch(
                f"/api/v1/users/{user_ids['teacher']}",
                headers=adm_headers,
                json={"role": "FORM_TEACHER"},
            )
            assert role_upgrade.status_code == 200
            assert role_upgrade.json()["role"] == "FORM_TEACHER"

            perm_upgrade = await client.patch(
                f"/api/v1/users/{user_ids['teacher']}/permissions",
                headers=adm_headers,
                json={"is_exam_officer": True, "is_class_teacher": True},
            )
            assert perm_upgrade.status_code == 200
            assert perm_upgrade.json()["is_exam_officer"] is True

            # Login all newly created roles
            for key, email, _ in staff_specs:
                l_res = await client.post(
                    "/api/v1/auth/login",
                    headers={"X-Tenant-ID": tenant_id},
                    data={"username": email, "password": "TestUser123!"},
                )
                assert l_res.status_code == 200
                tokens[key] = {
                    "Authorization": f"Bearer {l_res.json()['access_token']}",
                    "X-Tenant-ID": tenant_id,
                }

            # =========================================================================
            # STAGE 3: ACADEMIC SETUP, ENROLLMENT & PARENT MULTI-WARD CLAIMING
            # =========================================================================
            arm_res = await client.post(
                "/api/v1/academic/class-arms",
                headers=adm_headers,
                json={"name": f"SS2 GOLD {run_tag}", "form_teacher_id": user_ids["teacher"]},
            )
            assert arm_res.status_code == 201
            class_arm_id = arm_res.json()["id"]
            created_class_id = uuid.UUID(class_arm_id)

            subj_res = await client.post(
                "/api/v1/academic/subjects",
                headers=adm_headers,
                json={"name": f"Further Mathematics {run_tag}", "code": f"FMA-{run_tag}"},
            )
            assert subj_res.status_code == 201
            subject_id = subj_res.json()["id"]
            created_subject_id = uuid.UUID(subject_id)

            # Enroll 2 siblings
            wards = []
            for idx, first_name in enumerate(["Chinedu", "Amaka"], start=1):
                st_res = await client.post(
                    "/api/v1/students/",
                    headers=adm_headers,
                    json={
                        "first_name": first_name,
                        "last_name": "Okafor",
                        "class_arm_id": class_arm_id,
                        "parent_phone": "08099998888",
                    },
                )
                assert st_res.status_code == 201
                st_data = st_res.json()
                wards.append(st_data)
                created_student_ids.append(uuid.UUID(st_data["id"]))

                # Parent claims ward
                claim_res = await client.post(
                    "/api/v1/parents/wards/claim",
                    headers=tokens["parent"],
                    json={"admission_number": st_data["admission_number"], "relationship_type": "FATHER"},
                )
                assert claim_res.status_code == 201, f"Ward claim failed: {claim_res.text}"

            wards_list = await client.get("/api/v1/parents/wards", headers=tokens["parent"])
            assert wards_list.status_code == 200
            assert len(wards_list.json()) == 2

            # =========================================================================
            # STAGE 4: RESULT WORKFLOW & FEE CLEARANCE GATE (HTTP 402 ENFORCEMENT)
            # =========================================================================
            # Bursar creates fee item & persistent invoices (₦200,000 each)
            fee_res = await client.post(
                "/api/v1/fees/items",
                headers=tokens["bursar"],
                json={
                    "title": "First Term Tuition",
                    "amount": 200000.0,
                    "fee_type": "MANDATORY",
                    "session": "2025/2026",
                    "term": "First Term",
                },
            )
            assert fee_res.status_code == 201
            created_fee_id = uuid.UUID(fee_res.json()["id"])

            async with AsyncSessionLocal() as db:
                invoices = []
                for w in wards:
                    inv = Invoice(
                        school_id=uuid.UUID(tenant_id),
                        student_id=uuid.UUID(w["id"]),
                        title="First Term Tuition",
                        session="2025/2026",
                        term="First Term",
                        total_amount=200000.0,
                        amount_paid=0.0,
                        status=InvoiceStatus.UNPAID,
                    )
                    db.add(inv)
                    invoices.append(inv)
                await db.commit()
                for inv in invoices:
                    await db.refresh(inv)
                    created_invoice_ids.append(inv.id)

            # Upload -> Submit -> Compile -> VP Approve -> Publish results
            upload_res = await client.post(
                f"/api/v1/results/batch-upload?class_arm_id={class_arm_id}",
                headers=adm_headers,
                json=[
                    {
                        "student_id": wards[0]["id"],
                        "subject_id": subject_id,
                        "session": "2025/2026",
                        "term": "First Term",
                        "test1_score": 18,
                        "test2_score": 19,
                        "assignment_score": 9,
                        "exam_score": 44,
                    }
                ],
            )
            assert upload_res.status_code == 201

            for target_status, actor_headers in [
                ("SUBMITTED_BY_TEACHER", tokens["teacher"]),
                ("COMPILED_BY_CLASS_TEACHER", tokens["teacher"]),
                ("APPROVED_BY_VP", tokens["vp"]),
                ("PUBLISHED", tokens["teacher"]),  # Upgraded Exam Officer!
            ]:
                st_upd = await client.patch(
                    "/api/v1/results/status",
                    headers=actor_headers,
                    json={
                        "session": "2025/2026",
                        "term": "First Term",
                        "class_arm_id": class_arm_id,
                        "target_status": target_status,
                    },
                )
                assert st_upd.status_code == 200, f"Transition to {target_status} failed: {st_upd.text}"

            # Generate scratch PIN & verify HTTP 402 gate blocks unpaid student
            pin_gen = await client.post(
                "/api/v1/pins/generate",
                headers=tokens["bursar"],
                json={"quantity": 1, "max_uses": 5},
            )
            assert pin_gen.status_code == 201

            async with AsyncSessionLocal() as db:
                pin_row = (
                    await db.execute(
                        select(ResultPin).where(ResultPin.school_id == uuid.UUID(tenant_id)).order_by(ResultPin.id.desc())
                    )
                ).scalars().first()
                pin_code = pin_row.pin_code
                created_pin_codes.append(pin_code)

            blocked_view = await client.post(
                "/api/v1/results/verify-and-view",
                headers={"X-Tenant-ID": tenant_id},
                json={
                    "admission_number": wards[0]["admission_number"],
                    "pin_code": pin_code,
                    "session": "2025/2026",
                    "term": "First Term",
                },
            )
            assert blocked_view.status_code == 402, f"Expected 402 fee lock, got {blocked_view.status_code}"

            # =========================================================================
            # STAGE 5: BATCH PAYMENT THRESHOLD, PAYSTACK WEBHOOK & CONCURRENCY STRESS
            # =========================================================================
            # 5a. Reject payment below 50% threshold (₦50,000 < ₦100,000)
            below_min = await client.post(
                "/api/v1/payments/initialize-batch",
                headers=tokens["parent"],
                json={
                    "payer_email": f"parent.{run_tag}@gmail.com",
                    "invoices": [
                        {
                            "student_id": wards[0]["id"],
                            "invoice_id": str(created_invoice_ids[0]),
                            "title": "First Term Tuition",
                            "amount": 50000.0,
                        }
                    ],
                },
            )
            assert below_min.status_code == 400

            # 5b. Initialize valid full batch checkout for both wards (₦200k + ₦200k + ₦1k markup)
            mock_paystack_payload = {
                "status": True,
                "data": {
                    "authorization_url": "https://checkout.paystack.com/diag_mock",
                    "access_code": f"acc_{run_tag}",
                },
            }

            with patch(
                "app.api.v1.endpoints.payments._post_to_paystack",
                new=AsyncMock(return_value=mock_paystack_payload),
            ):
                batch_init = await client.post(
                    "/api/v1/payments/initialize-batch",
                    headers=tokens["parent"],
                    json={
                        "payer_email": f"parent.{run_tag}@gmail.com",
                        "invoices": [
                            {
                                "student_id": wards[0]["id"],
                                "invoice_id": str(created_invoice_ids[0]),
                                "title": "First Term Tuition",
                                "amount": 200000.0,
                            },
                            {
                                "student_id": wards[1]["id"],
                                "invoice_id": str(created_invoice_ids[1]),
                                "title": "First Term Tuition",
                                "amount": 200000.0,
                            },
                        ],
                    },
                )
            assert batch_init.status_code == 200, f"Batch init failed: {batch_init.text}"
            batch_data = batch_init.json()
            batch_ref = batch_data["reference"]
            created_tx_refs.append(batch_ref)
            assert batch_data["total_charged"] == 401000.0

            # 5c. RACE CONDITION STRESS TEST: Fire 15 simultaneous identical Paystack webhooks!
            webhook_body = json.dumps(
                {
                    "event": "charge.success",
                    "data": {
                        "reference": batch_ref,
                        "channel": "card",
                        "metadata": {
                            "payer_name": "Chief Okafor",
                            "invoices": [
                                {
                                    "student_id": wards[0]["id"],
                                    "invoice_id": str(created_invoice_ids[0]),
                                    "title": "First Term Tuition",
                                    "amount": 200000.0,
                                },
                                {
                                    "student_id": wards[1]["id"],
                                    "invoice_id": str(created_invoice_ids[1]),
                                    "title": "First Term Tuition",
                                    "amount": 200000.0,
                                },
                            ],
                        },
                    },
                }
            ).encode("utf-8")
            sig = _sign_paystack_payload(webhook_body)

            webhook_responses = await asyncio.gather(
                *[
                    client.post(
                        "/api/v1/payments/webhook",
                        content=webhook_body,
                        headers={"X-Paystack-Signature": sig, "Content-Type": "application/json"},
                    )
                    for _ in range(15)
                ]
            )
            assert all(r.status_code == 200 for r in webhook_responses)

            # Verify DB row lock prevented double-crediting (must be ₦200,000, NOT ₦3,000,000)
            async with AsyncSessionLocal() as db:
                inv1 = (await db.execute(select(Invoice).where(Invoice.id == created_invoice_ids[0]))).scalars().first()
                assert inv1.amount_paid == 200000.0, f"Race condition detected! Paid={inv1.amount_paid}"
                assert inv1.status == InvoiceStatus.PAID

            # 5d. Verify dual-layer segregated receipts & PDF generation
            ward1_receipts = await client.get(
                f"/api/v1/parents/receipts?student_id={wards[0]['id']}",
                headers=tokens["parent"],
            )
            assert ward1_receipts.status_code == 200
            assert len(ward1_receipts.json()) == 1
            assert ward1_receipts.json()[0]["amount_paid"] == 200000.0

            pdf_res = await client.get(f"/api/v1/payments/receipts/{batch_ref}/pdf")
            assert pdf_res.status_code == 200
            assert pdf_res.headers["content-type"] == "application/pdf"

            # 5e. Verify result portal unlocks (HTTP 200) now that fees are paid!
            unlocked_view = await client.post(
                "/api/v1/results/verify-and-view",
                headers={"X-Tenant-ID": tenant_id},
                json={
                    "admission_number": wards[0]["admission_number"],
                    "pin_code": pin_code,
                    "session": "2025/2026",
                    "term": "First Term",
                },
            )
            assert unlocked_view.status_code == 200
            assert unlocked_view.json()["term_average"] == 90.0

            # =========================================================================
            # STAGE 6: HIGH-CONCURRENCY READ BURST (60 SIMULTANEOUS PORTAL REQUESTS)
            # =========================================================================
            burst_tasks = []
            for _ in range(20):
                burst_tasks.append(client.get("/api/v1/schools/config", headers={"X-Tenant-ID": tenant_id}))
                burst_tasks.append(client.get("/api/v1/parents/wards", headers=tokens["parent"]))
                burst_tasks.append(client.get("/api/v1/results/audits", headers=adm_headers))

            burst_results = await asyncio.gather(*burst_tasks)
            failed = [r.status_code for r in burst_results if r.status_code != 200]
            assert not failed, f"Concurrency burst failures: {failed}"

    finally:
        # Clean up temporary diagnostic rows so St. Gregory's DB stays spotless
        async with AsyncSessionLocal() as db:
            if created_tx_refs:
                tx_rows = (
                    await db.execute(select(PaymentTransaction.id).where(PaymentTransaction.reference.in_(created_tx_refs)))
                ).scalars().all()
                if tx_rows:
                    await db.execute(delete(PaymentReceipt).where(PaymentReceipt.transaction_id.in_(tx_rows)))
                await db.execute(delete(PaymentTransaction).where(PaymentTransaction.reference.in_(created_tx_refs)))
            if created_pin_codes:
                await db.execute(delete(ResultPin).where(ResultPin.pin_code.in_(created_pin_codes)))
            if created_invoice_ids:
                await db.execute(delete(Invoice).where(Invoice.id.in_(created_invoice_ids)))
            if created_student_ids:
                await db.execute(delete(Result).where(Result.student_id.in_(created_student_ids)))
                await db.execute(delete(ParentStudentLink).where(ParentStudentLink.student_id.in_(created_student_ids)))
                await db.execute(delete(Student).where(Student.id.in_(created_student_ids)))
            if created_fee_id:
                await db.execute(delete(FeeItem).where(FeeItem.id == created_fee_id))
            if created_subject_id:
                await db.execute(delete(Subject).where(Subject.id == created_subject_id))
            if created_class_id:
                await db.execute(delete(ResultStatusAudit).where(ResultStatusAudit.class_arm_id == created_class_id))
                await db.execute(delete(ClassArm).where(ClassArm.id == created_class_id))
            if created_user_ids:
                await db.execute(delete(User).where(User.id.in_(created_user_ids)))
            await db.commit()