# tests/test_full_diagnostics.py

import asyncio
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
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
from app.models.school import School, SchoolGroup
from app.models.student import Student
from app.models.user import User, UserRole
from app.services.pdf_service import PDFGeneratorService


def _sign_paystack_payload(body_bytes: bytes) -> str:
    return hmac.new(
        settings.PAYSTACK_SECRET_KEY.encode("utf-8"),
        body_bytes,
        hashlib.sha512,
    ).hexdigest()


@pytest.mark.asyncio
async def test_full_system_diagnostics_and_concurrency():
    run_tag = uuid.uuid4().hex[:6]
    created_group_ids = []
    created_branch_ids = []
    created_user_ids = []
    created_student_ids = []
    created_invoice_ids = []
    created_tx_refs = []
    created_pin_codes = []
    created_class_ids = []
    created_subject_ids = []
    created_fee_ids = []

    # 0. Ensure Platform SuperAdmin exists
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
            await db.commit()

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # =========================================================================
            # STAGE 1: SUPERADMIN AUTH & MULTI-BRANCH TENANT ONBOARDING
            # =========================================================================
            sa_login = await client.post(
                "/api/v1/auth/login",
                data={"username": "superadmin@platform.com", "password": "SuperAdmin123!"},
            )
            assert sa_login.status_code == 200, f"SuperAdmin login failed: {sa_login.text}"
            sa_token = sa_login.json()["access_token"]
            sa_headers = {"Authorization": f"Bearer {sa_token}"}

            proprietor_email = f"proprietor.{run_tag}@apexacademy.edu.ng"
            onboard_res = await client.post(
                "/api/v1/admin/schools/",
                headers=sa_headers,
                json={
                    "name": f"Apex Multi-Campus Academy {run_tag}",
                    "slug": f"apex-{run_tag}",
                    "subdomain": f"apex-{run_tag}",
                    "tier": 3,  # Tier 2 Multi-Branch -> max_branches = 3, provisions TENANT_ADMIN
                    "head_office_address": "Plot 10, Adetokunbo Ademola Crescent, Wuse 2",
                    "city": "Abuja",
                    "state": "FCT",
                    "branch_name": "Wuse 2 Campus",
                    "branch_code": "WUS",
                    "branch_phone": "+2348011112222",
                    "admin_email": proprietor_email,
                    "admin_full_name": "Dr. Emeka Eze",
                    "admin_password": "ProprietorPass123!",
                    "admin_phone": "+2348011112222",
                },
            )
            assert onboard_res.status_code == 201, f"Onboarding failed: {onboard_res.text}"
            onboard_data = onboard_res.json()
            group_id = onboard_data["school_group_id"]
            branch1_id = onboard_data["school_id"]
            created_group_ids.append(uuid.UUID(group_id))
            created_branch_ids.append(uuid.UUID(branch1_id))
            created_user_ids.append(uuid.UUID(onboard_data["admin_user_id"]))

            assert onboard_data["admin_role"] == "TENANT_ADMIN"
            assert onboard_data["max_branches"] == 3
            assert onboard_data["branch_code"] == "WUS"
            assert "Wuse 2" in (onboard_data["formatted_location"] or "")

            # Group Proprietor logs in without X-Tenant-ID (consolidated mode) and with branch header
            prop_login = await client.post(
                "/api/v1/auth/login",
                data={"username": proprietor_email, "password": "ProprietorPass123!"},
            )
            assert prop_login.status_code == 200
            prop_token = prop_login.json()["access_token"]
            prop_group_headers = {"Authorization": f"Bearer {prop_token}"}
            prop_b1_headers = {"Authorization": f"Bearer {prop_token}", "X-Tenant-ID": branch1_id}

            # Cross-group login lock check
            foreign_login = await client.post(
                "/api/v1/auth/login",
                headers={"X-Tenant-ID": str(uuid.uuid4())},
                data={"username": proprietor_email, "password": "ProprietorPass123!"},
            )
            assert foreign_login.status_code == 401

            # Verify public config reflects Group HQ + Branch 1 location
            cfg_res = await client.get("/api/v1/schools/config", headers={"X-Tenant-ID": branch1_id})
            assert cfg_res.status_code == 200
            cfg_data = cfg_res.json()
            assert cfg_data["branch_name"] == "Wuse 2 Campus"
            assert "Wuse 2" in cfg_data["formatted_location"]
            assert cfg_data["max_branches"] == 3

            # =========================================================================
            # STAGE 2: BRANCH CREATION, QUOTA ENFORCEMENT & MULTIPLE PRINCIPALS
            # =========================================================================
            # Configure Paystack subaccount on Branch 1
            b1_patch = await client.patch(
                f"/api/v1/group/branches/{branch1_id}",
                headers=prop_group_headers,
                json={"paystack_subaccount_code": "ACCT_apex_wuse_test"},
            )
            assert b1_patch.status_code == 200

            # Create Branch 2 (Gwarinpa Campus) with initial Principal
            p1_gwa_email = f"principal.gwa.{run_tag}@apexacademy.edu.ng"
            b2_res = await client.post(
                "/api/v1/group/branches",
                headers=prop_group_headers,
                json={
                    "branch_name": "Gwarinpa Campus",
                    "branch_code": "GWA",
                    "slug": f"apex-gwa-{run_tag}",
                    "subdomain": f"apex-gwa-{run_tag}",
                    "branch_address": "15 Third Avenue, Gwarinpa",
                    "city": "Abuja",
                    "state": "FCT",
                    "branch_phone": "+2348033334444",
                    "paystack_subaccount_code": "ACCT_apex_gwarinpa_test",
                    "principal_email": p1_gwa_email,
                    "principal_full_name": "Mrs. Ngozi Adeyemi",
                    "principal_password": "PrincipalPass123!",
                    "principal_title": "Principal (Secondary)",
                    "principal_role": "PRINCIPAL",
                },
            )
            assert b2_res.status_code == 201, f"Branch 2 creation failed: {b2_res.text}"
            branch2_id = b2_res.json()["id"]
            created_branch_ids.append(uuid.UUID(branch2_id))
            assert len(b2_res.json()["principals"]) == 1
            created_user_ids.append(uuid.UUID(b2_res.json()["principals"][0]["id"]))

            # Appoint a SECOND Principal on Branch 2 (Multi-Principal campus test)
            p2_gwa_email = f"headprimary.gwa.{run_tag}@apexacademy.edu.ng"
            p2_res = await client.post(
                f"/api/v1/group/branches/{branch2_id}/principals",
                headers=prop_group_headers,
                json={
                    "email": p2_gwa_email,
                    "full_name": "Mr. Tunde Bakare",
                    "password": "PrincipalPass123!",
                    "staff_title": "Head of Primary",
                    "role": "PRINCIPAL",
                },
            )
            assert p2_res.status_code == 201
            assert p2_res.json()["staff_title"] == "Head of Primary"
            created_user_ids.append(uuid.UUID(p2_res.json()["id"]))

            # Create Branch 3 (Lugbe Campus) -> fills 3/3 quota
            b3_res = await client.post(
                "/api/v1/group/branches",
                headers=prop_group_headers,
                json={
                    "branch_name": "Lugbe Campus",
                    "branch_code": "LUG",
                    "slug": f"apex-lug-{run_tag}",
                    "branch_address": "Km 12 Airport Road, Lugbe",
                    "city": "Abuja",
                    "state": "FCT",
                },
            )
            assert b3_res.status_code == 201
            branch3_id = b3_res.json()["id"]
            created_branch_ids.append(uuid.UUID(branch3_id))

            # Attempt Branch 4 -> must fail with 403 BRANCH_QUOTA_EXCEEDED
            b4_blocked = await client.post(
                "/api/v1/group/branches",
                headers=prop_group_headers,
                json={
                    "branch_name": "Kubwa Campus",
                    "branch_code": "KUB",
                    "slug": f"apex-kub-{run_tag}",
                },
            )
            assert b4_blocked.status_code == 403, f"Expected 403 quota gate, got {b4_blocked.status_code}"

            # Verify Branch 2 Principal is strictly locked out of Branch 1
            p1_login = await client.post(
                "/api/v1/auth/login",
                headers={"X-Tenant-ID": branch2_id},
                data={"username": p1_gwa_email, "password": "PrincipalPass123!"},
            )
            assert p1_login.status_code == 200
            p1_b2_token = p1_login.json()["access_token"]

            cross_branch_attempt = await client.get(
                "/api/v1/users/",
                headers={"Authorization": f"Bearer {p1_b2_token}", "X-Tenant-ID": branch1_id},
            )
            assert cross_branch_attempt.status_code == 403, "Branch 2 Principal must not access Branch 1!"

            # =========================================================================
            # STAGE 3: BRANCH-SCOPED STAFF PERMISSIONS & CROSS-BRANCH STUDENT ENROLLMENT
            # =========================================================================
            staff_specs = [
                ("teacher", f"teacher.{run_tag}@apexacademy.edu.ng", "TEACHER"),
                ("vp", f"vp.{run_tag}@apexacademy.edu.ng", "VICE_PRINCIPAL_ACADEMIC"),
                ("bursar", f"bursar.{run_tag}@apexacademy.edu.ng", "BURSAR"),
                ("parent", f"parent.{run_tag}@gmail.com", "PARENT"),
            ]
            tokens = {}
            user_ids = {}

            for key, email, role in staff_specs:
                res = await client.post(
                    "/api/v1/users/",
                    headers=prop_b1_headers,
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

            # Grant teacher1 FORM_TEACHER + Exam Officer + Class Teacher permissions on Branch 1
            role_upgrade = await client.patch(
                f"/api/v1/users/{user_ids['teacher']}",
                headers=prop_b1_headers,
                json={"role": "FORM_TEACHER"},
            )
            assert role_upgrade.status_code == 200

            perm_upgrade = await client.patch(
                f"/api/v1/users/{user_ids['teacher']}/permissions",
                headers=prop_b1_headers,
                json={"is_exam_officer": True, "is_class_teacher": True},
            )
            assert perm_upgrade.status_code == 200
            assert perm_upgrade.json()["is_exam_officer"] is True

            for key, email, _ in staff_specs:
                l_res = await client.post(
                    "/api/v1/auth/login",
                    headers={"X-Tenant-ID": branch1_id},
                    data={"username": email, "password": "TestUser123!"},
                )
                assert l_res.status_code == 200
                tokens[key] = {
                    "Authorization": f"Bearer {l_res.json()['access_token']}",
                    "X-Tenant-ID": branch1_id,
                }

            # Verify teacher1's Exam Officer permission does NOT carry over to Branch 2
            teacher_b2_forbidden = await client.get(
                "/api/v1/students/",
                headers={"Authorization": tokens["teacher"]["Authorization"], "X-Tenant-ID": branch2_id},
            )
            assert teacher_b2_forbidden.status_code == 403

            # Create ClassArms & Subjects on Branch 1 and Branch 2
            arm1_res = await client.post(
                "/api/v1/academic/class-arms",
                headers=prop_b1_headers,
                json={"name": f"SS2 GOLD {run_tag}", "form_teacher_id": user_ids["teacher"]},
            )
            assert arm1_res.status_code == 201
            arm1_id = arm1_res.json()["id"]
            created_class_ids.append(uuid.UUID(arm1_id))

            prop_b2_headers = {"Authorization": f"Bearer {prop_token}", "X-Tenant-ID": branch2_id}
            arm2_res = await client.post(
                "/api/v1/academic/class-arms",
                headers=prop_b2_headers,
                json={"name": f"JSS3 DIAMOND {run_tag}"},
            )
            assert arm2_res.status_code == 201
            arm2_id = arm2_res.json()["id"]
            created_class_ids.append(uuid.UUID(arm2_id))

            subj_res = await client.post(
                "/api/v1/academic/subjects",
                headers=prop_b1_headers,
                json={"name": f"Further Mathematics {run_tag}", "code": f"FMA-{run_tag}"},
            )
            assert subj_res.status_code == 201
            subject_id = subj_res.json()["id"]
            created_subject_ids.append(uuid.UUID(subject_id))

            # Enroll Ward 1 in Branch 1 (Wuse 2) & Ward 2 in Branch 2 (Gwarinpa)
            w1_res = await client.post(
                "/api/v1/students/",
                headers=prop_b1_headers,
                json={
                    "first_name": "Chinedu",
                    "last_name": "Okafor",
                    "class_arm_id": arm1_id,
                    "parent_phone": "08099998888",
                },
            )
            assert w1_res.status_code == 201
            ward1 = w1_res.json()
            assert ward1["admission_number"].startswith("WUS-")
            assert ward1["branch_name"] == "Wuse 2 Campus"
            assert "Wuse 2" in ward1["branch_location"]
            created_student_ids.append(uuid.UUID(ward1["id"]))

            w2_res = await client.post(
                "/api/v1/students/",
                headers=prop_b2_headers,
                json={
                    "first_name": "Amaka",
                    "last_name": "Okafor",
                    "class_arm_id": arm2_id,
                    "parent_phone": "08099998888",
                },
            )
            assert w2_res.status_code == 201
            ward2 = w2_res.json()
            assert ward2["admission_number"].startswith("GWA-")
            assert ward2["branch_name"] == "Gwarinpa Campus"
            assert "Gwarinpa" in ward2["branch_location"]
            created_student_ids.append(uuid.UUID(ward2["id"]))

            # Parent claims BOTH wards across different branches from a single account
            for w in [ward1, ward2]:
                claim_res = await client.post(
                    "/api/v1/parents/wards/claim",
                    headers=tokens["parent"],
                    json={"admission_number": w["admission_number"], "relationship_type": "FATHER"},
                )
                assert claim_res.status_code == 201, f"Cross-branch ward claim failed: {claim_res.text}"

            wards_list = await client.get("/api/v1/parents/wards", headers=tokens["parent"])
            assert wards_list.status_code == 200
            wards_payload = wards_list.json()
            assert len(wards_payload) == 2
            assert {w["branch_name"] for w in wards_payload} == {"Wuse 2 Campus", "Gwarinpa Campus"}

            # =========================================================================
            # STAGE 4: RESULT APPROVAL WORKFLOW & FEE CLEARANCE GATE (HTTP 402)
            # =========================================================================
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
            created_fee_ids.append(uuid.UUID(fee_res.json()["id"]))

            # Create unpaid invoices on Branch 1 (Ward 1) and Branch 2 (Ward 2)
            async with AsyncSessionLocal() as db:
                inv1 = Invoice(
                    school_id=uuid.UUID(branch1_id),
                    student_id=uuid.UUID(ward1["id"]),
                    title="First Term Tuition",
                    session="2025/2026",
                    term="First Term",
                    total_amount=200000.0,
                    amount_paid=0.0,
                    status=InvoiceStatus.UNPAID,
                )
                inv2 = Invoice(
                    school_id=uuid.UUID(branch2_id),
                    student_id=uuid.UUID(ward2["id"]),
                    title="First Term Tuition",
                    session="2025/2026",
                    term="First Term",
                    total_amount=200000.0,
                    amount_paid=0.0,
                    status=InvoiceStatus.UNPAID,
                )
                db.add_all([inv1, inv2])
                await db.commit()
                await db.refresh(inv1)
                await db.refresh(inv2)
                created_invoice_ids.extend([inv1.id, inv2.id])

            upload_res = await client.post(
                f"/api/v1/results/batch-upload?class_arm_id={arm1_id}",
                headers=prop_b1_headers,
                json=[
                    {
                        "student_id": ward1["id"],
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
                ("PUBLISHED", tokens["teacher"]),
            ]:
                st_upd = await client.patch(
                    "/api/v1/results/status",
                    headers=actor_headers,
                    json={
                        "session": "2025/2026",
                        "term": "First Term",
                        "class_arm_id": arm1_id,
                        "target_status": target_status,
                    },
                )
                assert st_upd.status_code == 200, f"Transition to {target_status} failed: {st_upd.text}"

            pin_gen = await client.post(
                "/api/v1/pins/generate",
                headers=tokens["bursar"],
                json={"quantity": 1, "max_uses": 5},
            )
            assert pin_gen.status_code == 201

            async with AsyncSessionLocal() as db:
                pin_row = (
                    await db.execute(
                        select(ResultPin).where(ResultPin.school_id == uuid.UUID(branch1_id)).order_by(ResultPin.id.desc())
                    )
                ).scalars().first()
                pin_code = pin_row.pin_code
                created_pin_codes.append(pin_code)

            blocked_view = await client.post(
                "/api/v1/results/verify-and-view",
                headers={"X-Tenant-ID": branch1_id},
                json={
                    "admission_number": ward1["admission_number"],
                    "pin_code": pin_code,
                    "session": "2025/2026",
                    "term": "First Term",
                },
            )
            assert blocked_view.status_code == 402, f"Expected 402 fee lock, got {blocked_view.status_code}"

            # =========================================================================
            # STAGE 5: CROSS-BRANCH BATCH PAYMENT, PAYSTACK SPLIT & 15x WEBHOOK STRESS
            # =========================================================================
            below_min = await client.post(
                "/api/v1/payments/initialize-batch",
                headers=tokens["parent"],
                json={
                    "payer_email": f"parent.{run_tag}@gmail.com",
                    "invoices": [
                        {
                            "student_id": ward1["id"],
                            "invoice_id": str(created_invoice_ids[0]),
                            "title": "First Term Tuition",
                            "amount": 50000.0,
                        }
                    ],
                },
            )
            assert below_min.status_code == 400

            captured_paystack_payload = {}

            async def _mock_paystack_split(req, payload):
                captured_paystack_payload.update(payload)
                return {
                    "status": True,
                    "data": {
                        "authorization_url": "https://checkout.paystack.com/diag_multibranch",
                        "access_code": f"acc_{run_tag}",
                    },
                }

            with patch("app.api.v1.endpoints.payments._post_to_paystack", side_effect=_mock_paystack_split):
                batch_init = await client.post(
                    "/api/v1/payments/initialize-batch",
                    headers=tokens["parent"],
                    json={
                        "payer_email": f"parent.{run_tag}@gmail.com",
                        "invoices": [
                            {
                                "student_id": ward1["id"],
                                "invoice_id": str(created_invoice_ids[0]),
                                "title": "First Term Tuition",
                                "amount": 200000.0,
                            },
                            {
                                "student_id": ward2["id"],
                                "invoice_id": str(created_invoice_ids[1]),
                                "title": "First Term Tuition",
                                "amount": 200000.0,
                            },
                        ],
                    },
                )
            assert batch_init.status_code == 200, f"Cross-branch batch init failed: {batch_init.text}"
            batch_data = batch_init.json()
            batch_ref = batch_data["reference"]
            created_tx_refs.append(batch_ref)
            assert batch_data["total_charged"] == 401000.0

            # Verify Paystack multi-branch split routes each campus's tuition to its own subaccount
            assert "split" in captured_paystack_payload
            split_subs = {s["subaccount"]: s["share"] for s in captured_paystack_payload["split"]["subaccounts"]}
            assert split_subs == {
                "ACCT_apex_wuse_test": 20000000,
                "ACCT_apex_gwarinpa_test": 20000000,
            }

            # Fire 15 simultaneous identical Paystack webhooks!
            webhook_body = json.dumps(
                {
                    "event": "charge.success",
                    "data": {
                        "reference": batch_ref,
                        "channel": "card",
                        "metadata": {
                            "payer_name": "Chief Okafor",
                            "invoices": captured_paystack_payload["metadata"]["invoices"],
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

            # Verify both campus invoices settled accurately with zero race double-crediting
            async with AsyncSessionLocal() as db:
                db_inv1 = (await db.execute(select(Invoice).where(Invoice.id == created_invoice_ids[0]))).scalars().first()
                db_inv2 = (await db.execute(select(Invoice).where(Invoice.id == created_invoice_ids[1]))).scalars().first()
                assert db_inv1.amount_paid == 200000.0 and db_inv1.status == InvoiceStatus.PAID
                assert db_inv2.amount_paid == 200000.0 and db_inv2.status == InvoiceStatus.PAID

            # Verify cross-branch segregated receipts & PDF service
            all_receipts = await client.get("/api/v1/parents/receipts", headers=tokens["parent"])
            assert all_receipts.status_code == 200
            receipt_items = all_receipts.json()
            assert len(receipt_items) == 2
            assert {r["branch_name"] for r in receipt_items} == {"Wuse 2 Campus", "Gwarinpa Campus"}

            pdf_res = await client.get(f"/api/v1/payments/receipts/{batch_ref}/pdf")
            assert pdf_res.status_code == 200
            assert pdf_res.headers["content-type"] == "application/pdf"
            assert pdf_res.content.startswith(b"%PDF")

            # Verify PDFGeneratorService result sheet generation directly
            report_pdf = PDFGeneratorService.generate_result_sheet_pdf(
                school_name="Apex Multi-Campus Academy — Wuse 2 Campus",
                student_name="Chinedu Okafor",
                admission_number=ward1["admission_number"],
                class_name=f"SS2 GOLD {run_tag}",
                session="2025/2026",
                term="First Term",
                results=[{"subject": "Further Mathematics", "ca": 46.0, "exam": 44.0, "total": 90.0, "grade": "A1"}],
                branding={"primary_color": "#1E3A8A", "secondary_color": "#F59E0B"},
                branch_location="Plot 10, Adetokunbo Ademola Crescent, Wuse 2, Abuja, FCT",
                branch_phone="+2348011112222",
            )
            assert report_pdf.startswith(b"%PDF") and len(report_pdf) > 1000

            # Verify result portal unlocks (HTTP 200) now that fees are paid!
            unlocked_view = await client.post(
                "/api/v1/results/verify-and-view",
                headers={"X-Tenant-ID": branch1_id},
                json={
                    "admission_number": ward1["admission_number"],
                    "pin_code": pin_code,
                    "session": "2025/2026",
                    "term": "First Term",
                },
            )
            assert unlocked_view.status_code == 200
            assert unlocked_view.json()["term_average"] == 90.0

            # =========================================================================
            # STAGE 6: CONSOLIDATED GROUP OVERVIEW & INTER-BRANCH STUDENT TRANSFER
            # =========================================================================
            overview_res = await client.get("/api/v1/group/overview", headers=prop_group_headers)
            assert overview_res.status_code == 200
            ov = overview_res.json()
            assert ov["branches_used"] == 3
            assert ov["total_students"] == 2
            assert ov["total_collected"] == 400000.0
            assert ov["total_outstanding"] == 0.0

            transfer_res = await client.post(
                f"/api/v1/group/students/{ward1['id']}/transfer",
                headers=prop_group_headers,
                json={
                    "target_branch_id": branch2_id,
                    "target_class_arm_id": arm2_id,
                    "reason": "Family relocation to Gwarinpa",
                },
            )
            assert transfer_res.status_code == 200
            assert transfer_res.json()["to_branch"] == "Gwarinpa Campus"

            # =========================================================================
            # STAGE 7: HIGH-CONCURRENCY READ BURST (60 SIMULTANEOUS PORTAL REQUESTS)
            # =========================================================================
            burst_tasks = []
            for _ in range(15):
                burst_tasks.append(client.get("/api/v1/schools/config", headers={"X-Tenant-ID": branch1_id}))
                burst_tasks.append(client.get("/api/v1/parents/wards", headers=tokens["parent"]))
                burst_tasks.append(client.get("/api/v1/group/overview", headers=prop_group_headers))
                burst_tasks.append(client.get("/api/v1/results/audits", headers=prop_b1_headers))

            burst_results = await asyncio.gather(*burst_tasks)
            failed = [r.status_code for r in burst_results if r.status_code != 200]
            assert not failed, f"Concurrency burst failures: {failed}"

    finally:
        # Clean up all temporary multi-branch diagnostic records so DB stays spotless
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
            if created_fee_ids:
                await db.execute(delete(FeeItem).where(FeeItem.id.in_(created_fee_ids)))
            if created_subject_ids:
                await db.execute(delete(Subject).where(Subject.id.in_(created_subject_ids)))
            if created_class_ids:
                await db.execute(delete(ResultStatusAudit).where(ResultStatusAudit.class_arm_id.in_(created_class_ids)))
                await db.execute(delete(ClassArm).where(ClassArm.id.in_(created_class_ids)))
            if created_user_ids:
                await db.execute(delete(User).where(User.id.in_(created_user_ids)))
            if created_branch_ids:
                await db.execute(delete(School).where(School.id.in_(created_branch_ids)))
            if created_group_ids:
                await db.execute(delete(SchoolGroup).where(SchoolGroup.id.in_(created_group_ids)))
            await db.commit()