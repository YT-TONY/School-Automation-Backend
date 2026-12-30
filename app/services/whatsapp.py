# app/services/whatsapp.py

import json
import logging
import re
import uuid
from typing import Any, Dict, List, Optional

import httpx
import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.models.invoice import Invoice
from app.models.pin import ResultPin
from app.models.result import Result, ResultStatus
from app.models.school import School, SchoolGroup
from app.models.student import Student

logger = logging.getLogger(__name__)

redis_client = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
_local_session_fallback: Dict[str, str] = {}


def _normalize_ng_phone(raw_phone: str) -> str:
    digits = re.sub(r"\D", "", raw_phone or "")
    if digits.startswith("2340") and len(digits) == 14:
        return f"234{digits[4:]}"
    if digits.startswith("0") and len(digits) == 11:
        return f"234{digits[1:]}"
    if len(digits) == 10:
        return f"234{digits}"
    return digits


class WhatsAppBotService:

    @staticmethod
    def _session_key(phone_number_id: str, phone_number: str) -> str:
        return f"wa_session:{phone_number_id}:{phone_number}"

    @staticmethod
    def sanitize_template_param(value: Any, max_len: int = 200) -> str:
        cleaned = " ".join(str(value if value is not None else "-").split())
        return (cleaned or "-")[:max_len]

    @classmethod
    async def get_session(cls, phone_number_id: str, phone_number: str) -> Optional[Dict[str, Any]]:
        key = cls._session_key(phone_number_id, phone_number)
        try:
            data = await redis_client.get(key)
        except Exception:
            data = _local_session_fallback.get(key)
        return json.loads(data) if data else None

    @classmethod
    async def set_session(
        cls,
        phone_number_id: str,
        phone_number: str,
        session_data: Dict[str, Any],
        ttl: int = 600,
    ) -> None:
        key = cls._session_key(phone_number_id, phone_number)
        serialized = json.dumps(session_data)
        try:
            await redis_client.setex(key, ttl, serialized)
        except Exception:
            _local_session_fallback[key] = serialized

    @classmethod
    async def clear_session(cls, phone_number_id: str, phone_number: str) -> None:
        key = cls._session_key(phone_number_id, phone_number)
        try:
            await redis_client.delete(key)
        except Exception:
            _local_session_fallback.pop(key, None)

    @staticmethod
    def _build_portal_url(branch: School, path: str = "/portal/login") -> str:
        group = branch.school_group
        base_domain = settings.PORTAL_BASE_DOMAIN.strip().lstrip(".").rstrip("/")
        domain = (
            branch.custom_domain
            or (f"{branch.subdomain}.{base_domain}" if branch.subdomain else None)
            or (group.custom_domain if group else None)
            or base_domain
        )
        scheme = "http" if domain.startswith(("localhost", "127.0.0.1")) else "https"
        normalized_path = path if path.startswith("/") else f"/{path}"
        return f"{scheme}://{domain.rstrip('/')}{normalized_path}"

    @staticmethod
    async def _post_graph_message(
        payload: Dict[str, Any],
        access_token: Optional[str],
        phone_number_id: Optional[str],
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        if not access_token or not phone_number_id:
            return False

        version = settings.WHATSAPP_GRAPH_API_VERSION.strip("/")
        url = f"https://graph.facebook.com/{version}/{phone_number_id}/messages"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }

        async def _send(active_client: httpx.AsyncClient) -> bool:
            try:
                res = await active_client.post(url, json=payload, headers=headers)
                if res.status_code in (200, 201):
                    return True
                logger.error(
                    "Meta WhatsApp API error (status=%s, phone_number_id=%s): %s",
                    res.status_code,
                    phone_number_id,
                    res.text[:300],
                )
                return False
            except httpx.HTTPError as exc:
                logger.error(
                    "Meta WhatsApp request failed (phone_number_id=%s): %s",
                    phone_number_id,
                    exc,
                )
                return False

        if client is not None:
            return await _send(client)
        async with httpx.AsyncClient(timeout=10.0) as new_client:
            return await _send(new_client)

    @classmethod
    async def send_message(
        cls,
        to_phone: str,
        text: str,
        access_token: Optional[str],
        phone_number_id: Optional[str],
    ) -> bool:
        """Sends a free-form text message (valid inside the 24-hour customer reply window)."""
        clean_phone = _normalize_ng_phone(to_phone)
        if not clean_phone:
            return False

        payload = {
            "messaging_product": "whatsapp",
            "to": clean_phone,
            "type": "text",
            "text": {"body": text},
        }
        return await cls._post_graph_message(payload, access_token, phone_number_id)

    @classmethod
    async def send_template_message(
        cls,
        to_phone: str,
        template_name: str,
        language_code: Optional[str] = None,
        components: Optional[List[Dict[str, Any]]] = None,
        access_token: Optional[str] = None,
        phone_number_id: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """
        Sends an approved Meta message template (required for business-initiated messages
        outside the 24-hour window, such as payment receipts or onboarding activation invites).
        """
        clean_phone = _normalize_ng_phone(to_phone)
        if not clean_phone:
            return False

        template_obj: Dict[str, Any] = {
            "name": template_name,
            "language": {"code": language_code or settings.WHATSAPP_TEMPLATE_LANGUAGE},
        }
        if components:
            template_obj["components"] = components

        payload = {
            "messaging_product": "whatsapp",
            "to": clean_phone,
            "type": "template",
            "template": template_obj,
        }
        return await cls._post_graph_message(payload, access_token, phone_number_id, client=client)

    @classmethod
    async def send_payment_receipt_alert(
        cls,
        branch: School,
        student: Student,
        amount_paid: float,
        receipt_number: str,
        reference: str,
    ) -> bool:
        """Outbound payment confirmation alert sent via approved Meta utility template."""
        wa_cfg = branch.resolve_whatsapp_config()
        token = wa_cfg.get("access_token")
        phone_number_id = wa_cfg.get("phone_number_id")
        if not wa_cfg.get("enabled") or not token or not phone_number_id or not student.parent_phone:
            return False

        enquiries = wa_cfg.get("display_number") or branch.branch_phone or "School Bursary"
        components = [
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": cls.sanitize_template_param(branch.full_branch_title)},
                    {"type": "text", "text": cls.sanitize_template_param(student.full_name)},
                    {"type": "text", "text": cls.sanitize_template_param(student.admission_number)},
                    {"type": "text", "text": f"{float(amount_paid):,.2f}"},
                    {"type": "text", "text": cls.sanitize_template_param(receipt_number)},
                    {"type": "text", "text": cls.sanitize_template_param(reference)},
                    {"type": "text", "text": cls.sanitize_template_param(enquiries)},
                ],
            }
        ]
        return await cls.send_template_message(
            to_phone=student.parent_phone,
            template_name=settings.WHATSAPP_TEMPLATE_PAYMENT_RECEIPT,
            language_code=settings.WHATSAPP_TEMPLATE_LANGUAGE,
            components=components,
            access_token=token,
            phone_number_id=phone_number_id,
        )

    @classmethod
    async def _find_student_by_admission(
        cls,
        adm_no: str,
        matched_branch: Optional[School],
        matched_group: Optional[SchoolGroup],
        db: AsyncSession,
    ) -> Optional[Student]:
        """Resolves student within a branch-dedicated WhatsApp line or across all campuses on a central group line."""
        query = (
            select(Student)
            .options(selectinload(Student.school).selectinload(School.school_group))
            .where(Student.admission_number.ilike(adm_no.strip()))
        )

        if matched_branch:
            query = query.where(Student.school_id == matched_branch.id)
        elif matched_group:
            active_branch_ids = [b.id for b in matched_group.branches if b.is_active]
            if not active_branch_ids:
                return None
            query = query.where(Student.school_id.in_(active_branch_ids))
        else:
            return None

        res = await db.execute(query)
        return res.scalars().first()

    @classmethod
    async def process_incoming_message(cls, message_data: dict, phone_number_id: str, db: AsyncSession) -> None:
        sender_phone = message_data.get("from")
        text_body = (message_data.get("text") or {}).get("body", "").strip()

        if not sender_phone or not text_body:
            return

        # 1. Tenant Resolution: branch-level WhatsApp override first, then SchoolGroup central number
        branch_res = await db.execute(
            select(School)
            .options(selectinload(School.school_group))
            .where(
                School.whatsapp_phone_number_id == phone_number_id,
                School.is_active.is_(True),
                School.tier >= 2,
            )
        )
        matched_branch = branch_res.scalars().first()
        matched_group: Optional[SchoolGroup] = matched_branch.school_group if matched_branch else None

        if not matched_branch:
            grp_res = await db.execute(
                select(SchoolGroup)
                .options(selectinload(SchoolGroup.branches))
                .where(
                    SchoolGroup.whatsapp_phone_number_id == phone_number_id,
                    SchoolGroup.is_active.is_(True),
                    SchoolGroup.tier >= 2,
                )
            )
            matched_group = grp_res.scalars().first()

        if not matched_branch and not matched_group:
            return

        # Verify WhatsApp bot is enabled & resolve credentials purely from PostgreSQL
        if matched_branch:
            wa_cfg = matched_branch.resolve_whatsapp_config()
            if not wa_cfg.get("enabled") or wa_cfg.get("phone_number_id") != phone_number_id:
                return
            access_token = wa_cfg.get("access_token")
            portal_title = matched_branch.full_branch_title
            location_banner = f"📍 _{matched_branch.formatted_location}_\n" if matched_branch.formatted_location else ""
        else:
            assert matched_group is not None
            if not (matched_group.settings or {}).get("enable_whatsapp_bot", False):
                return
            access_token = matched_group.whatsapp_access_token
            portal_title = f"{matched_group.name} (All Campuses)"
            location_banner = (
                f"📍 _HQ: {matched_group.formatted_hq_location}_\n"
                if matched_group.formatted_hq_location
                else ""
            )

        if not access_token:
            return

        # 2. Retrieve or Initialize Tenant-Scoped Conversation Session
        session = await cls.get_session(phone_number_id, sender_phone)
        command = text_body.upper()

        if command in {"HI", "HELLO", "MENU", "CANCEL", "START", "0"}:
            await cls.clear_session(phone_number_id, sender_phone)
            menu_text = (
                f"🏫 *Welcome to {portal_title}*\n"
                f"{location_banner}"
                f"-----------------------------------------\n"
                f"Please reply with a number to choose an option:\n\n"
                f"1️⃣ *Check Student Result*\n"
                f"2️⃣ *Check Fee Balance*\n"
                f"0️⃣ *Main Menu / Cancel*\n\n"
                f"_Powered by Nexoraa School OS_"
            )
            await cls.send_message(sender_phone, menu_text, access_token, phone_number_id)
            await cls.set_session(phone_number_id, sender_phone, {"step": "MAIN_MENU"})
            return

        step = session.get("step") if session else None

        # 3. Main Menu Branching
        if step == "MAIN_MENU" or not session:
            if text_body == "1":
                msg = "📄 *Result Checker*\nPlease enter the Student's *Admission Number* (e.g. WUS-OKAFOR482019):"
                await cls.send_message(sender_phone, msg, access_token, phone_number_id)
                await cls.set_session(phone_number_id, sender_phone, {"step": "AWAITING_RESULT_ADM"})
            elif text_body == "2":
                msg = "💰 *Fee Balance Checker*\nPlease enter the Student's *Admission Number* (e.g. WUS-OKAFOR482019):"
                await cls.send_message(sender_phone, msg, access_token, phone_number_id)
                await cls.set_session(phone_number_id, sender_phone, {"step": "AWAITING_FEE_ADM"})
            else:
                msg = "❓ *Unrecognized option.* Reply *1* to Check Result, *2* for Fee Balance, or *0* for Main Menu."
                await cls.send_message(sender_phone, msg, access_token, phone_number_id)
            return

        # 4. Result Check Flow - Step A: Admission Number
        if step == "AWAITING_RESULT_ADM":
            adm_no = text_body.strip()
            student = await cls._find_student_by_admission(adm_no, matched_branch, matched_group, db)

            if not student:
                msg = (
                    f"❌ Student with Admission Number *{adm_no}* was not found.\n"
                    f"Please re-enter a valid Admission Number or reply *0* to cancel:"
                )
                await cls.send_message(sender_phone, msg, access_token, phone_number_id)
                return

            campus_label = student.branch_name or "Main Campus"
            msg = (
                f"✅ Student Found: *{student.full_name}*\n"
                f"🏫 Campus: *{campus_label}*\n"
                f"🔑 Please enter your 12-digit *Scratch PIN Code*:"
            )
            await cls.send_message(sender_phone, msg, access_token, phone_number_id)
            await cls.set_session(
                phone_number_id,
                sender_phone,
                {
                    "step": "AWAITING_PIN",
                    "school_id": str(student.school_id),
                    "student_id": str(student.id),
                },
            )
            return

        # 4. Result Check Flow - Step B: Fee Clearance Gate, Locked PIN Check & Result Output
        if step == "AWAITING_PIN":
            pin_code = text_body.strip().upper()
            try:
                student_uuid = uuid.UUID(session["student_id"])
            except (KeyError, ValueError, TypeError):
                await cls.clear_session(phone_number_id, sender_phone)
                return

            student_res = await db.execute(
                select(Student)
                .options(selectinload(Student.school).selectinload(School.school_group))
                .where(Student.id == student_uuid)
            )
            student = student_res.scalars().first()
            if not student or not student.school:
                await cls.clear_session(phone_number_id, sender_phone)
                return

            # Defense-in-depth tenant boundary check
            student_branch = student.school
            if matched_branch and student_branch.id != matched_branch.id:
                await cls.clear_session(phone_number_id, sender_phone)
                return
            if not matched_branch and matched_group and student_branch.school_group_id != matched_group.id:
                await cls.clear_session(phone_number_id, sender_phone)
                return

            branch_settings = student_branch.settings or {}
            current_session = branch_settings.get("current_session", "2025/2026")
            current_term = branch_settings.get("current_term", "First Term")

            # Fee Clearance Gate before consuming PIN
            fee_threshold = float(branch_settings.get("result_release_fee_threshold", 100))
            inv_res = await db.execute(
                select(Invoice).where(
                    Invoice.student_id == student.id,
                    Invoice.school_id == student_branch.id,
                    Invoice.session == current_session,
                    Invoice.term == current_term,
                )
            )
            term_invoices: List[Invoice] = list(inv_res.scalars().all())
            total_billed = sum(float(inv.total_amount or 0) for inv in term_invoices)
            total_paid = sum(float(inv.amount_paid or 0) for inv in term_invoices)

            if total_billed > 0:
                paid_pct = (total_paid / total_billed) * 100.0
                if paid_pct < fee_threshold:
                    balance_due = max(0.0, total_billed - total_paid)
                    pay_url = cls._build_portal_url(student_branch)
                    lock_msg = (
                        f"🔒 *Result Access Locked — Outstanding Fees*\n"
                        f"-----------------------------------------\n"
                        f"🏫 *Campus:* {student_branch.full_branch_title}\n"
                        f"👤 *Student:* {student.full_name}\n"
                        f"💰 *Outstanding Balance:* ₦{balance_due:,.2f}\n"
                        f"📋 *Required Clearance:* {fee_threshold:.0f}% of term fees\n\n"
                        f"Your Scratch PIN was *not* deducted. Complete fee clearance on the parent portal to unlock:\n{pay_url}"
                    )
                    await cls.send_message(sender_phone, lock_msg, access_token, phone_number_id)
                    await cls.clear_session(phone_number_id, sender_phone)
                    return

            # Lock Scratch PIN row to avoid concurrent double-deduction
            pin_res = await db.execute(
                select(ResultPin)
                .where(
                    ResultPin.school_id == student_branch.id,
                    ResultPin.pin_code == pin_code,
                    ResultPin.is_active.is_(True),
                )
                .with_for_update()
            )
            pin = pin_res.scalars().first()

            if not pin or pin.times_used >= pin.max_uses:
                msg = "❌ *Invalid or exhausted Scratch PIN.* Please check the PIN code and try again, or reply *0* to cancel:"
                await cls.send_message(sender_phone, msg, access_token, phone_number_id)
                return

            results_res = await db.execute(
                select(Result)
                .options(selectinload(Result.subject))
                .where(
                    Result.school_id == student_branch.id,
                    Result.student_id == student.id,
                    Result.session == current_session,
                    Result.term == current_term,
                    Result.status == ResultStatus.PUBLISHED,
                )
            )
            student_results = results_res.scalars().all()

            if not student_results:
                msg = f"⚠️ No published results found for *{student.full_name}* for {current_session} {current_term}."
                await cls.send_message(sender_phone, msg, access_token, phone_number_id)
                await cls.clear_session(phone_number_id, sender_phone)
                return

            pin.times_used += 1
            await db.commit()

            total_score = sum(float(r.total_score or 0) for r in student_results)
            avg_score = total_score / len(student_results)

            lines = [f"🌟 *{student_branch.full_branch_title.upper()}*"]
            if student_branch.formatted_location:
                lines.append(f"📍 _{student_branch.formatted_location}_")
            lines.extend([
                "-----------------------------------------",
                f"👤 *Student:* {student.full_name}",
                f"🆔 *Adm No:* {student.admission_number}",
                f"📅 *Term:* {current_session} | {current_term}",
                "-----------------------------------------",
            ])

            for r in student_results:
                subj_label = getattr(r, "subject_name", None) or (
                    r.subject.name if getattr(r, "subject", None) else "Subject"
                )
                lines.append(f"• *{subj_label}*: {float(r.total_score or 0):.1f}% ({r.grade_letter})")

            pdf_url = cls._build_portal_url(
                student_branch,
                f"/results/download/{student.id}?session={current_session}&term={current_term}",
            )
            lines.extend([
                "-----------------------------------------",
                f"📊 *Total:* {total_score:.1f} | *Average:* {avg_score:.1f}%",
                f"\n📄 *Download Signed Official PDF Card:*\n{pdf_url}",
            ])

            await cls.send_message(sender_phone, "\n".join(lines), access_token, phone_number_id)
            await cls.clear_session(phone_number_id, sender_phone)
            return

        # 5. Live Fee Balance Check Flow
        if step == "AWAITING_FEE_ADM":
            adm_no = text_body.strip()
            student = await cls._find_student_by_admission(adm_no, matched_branch, matched_group, db)

            if not student or not student.school:
                msg = (
                    f"❌ Student with Admission Number *{adm_no}* was not found.\n"
                    f"Please re-enter Admission Number or reply *0* to cancel:"
                )
                await cls.send_message(sender_phone, msg, access_token, phone_number_id)
                return

            student_branch = student.school
            branch_settings = student_branch.settings or {}
            current_session = branch_settings.get("current_session", "2025/2026")
            current_term = branch_settings.get("current_term", "First Term")

            inv_res = await db.execute(
                select(Invoice).where(
                    Invoice.student_id == student.id,
                    Invoice.school_id == student_branch.id,
                    Invoice.session == current_session,
                    Invoice.term == current_term,
                )
            )
            invoices = list(inv_res.scalars().all())

            if not invoices:
                all_inv_res = await db.execute(
                    select(Invoice).where(
                        Invoice.student_id == student.id,
                        Invoice.school_id == student_branch.id,
                    )
                )
                invoices = list(all_inv_res.scalars().all())

            portal_pay_url = cls._build_portal_url(student_branch)
            location_line = f"📍 _{student_branch.formatted_location}_\n" if student_branch.formatted_location else ""

            if not invoices:
                fee_msg = (
                    f"💰 *Fee Account Summary — {student_branch.full_branch_title}*\n"
                    f"{location_line}"
                    f"-----------------------------------------\n"
                    f"👤 *Student:* {student.full_name} ({student.admission_number})\n"
                    f"✅ No pending invoices found for {current_session} ({current_term}).\n\n"
                    f"💳 *Parent Portal:* {portal_pay_url}"
                )
            else:
                total_billed = sum(float(i.total_amount or 0) for i in invoices)
                total_paid = sum(float(i.amount_paid or 0) for i in invoices)
                outstanding = max(0.0, total_billed - total_paid)

                item_lines = [
                    f"• {inv.title} ({inv.term}): ₦{float(inv.total_amount or 0):,.2f} "
                    f"(Paid: ₦{float(inv.amount_paid or 0):,.2f})"
                    for inv in invoices
                ]
                status_icon = "✅" if outstanding == 0 else "🔴"
                fee_msg = (
                    f"💰 *Fee Account Balance — {student_branch.full_branch_title}*\n"
                    f"{location_line}"
                    f"-----------------------------------------\n"
                    f"👤 *Student:* {student.full_name}\n"
                    f"🆔 *Adm No:* {student.admission_number}\n"
                    f"-----------------------------------------\n"
                    + "\n".join(item_lines)
                    + f"\n-----------------------------------------\n"
                    f"• Total Billed: ₦{total_billed:,.2f}\n"
                    f"• Total Paid: ₦{total_paid:,.2f}\n"
                    f"{status_icon} *Outstanding Balance:* ₦{outstanding:,.2f}\n\n"
                    f"💳 *Pay securely or download receipts on your portal:*\n{portal_pay_url}"
                )

            await cls.send_message(sender_phone, fee_msg, access_token, phone_number_id)
            await cls.clear_session(phone_number_id, sender_phone)
            return