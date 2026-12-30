# app/api/v1/endpoints/whatsapp.py

import hashlib
import hmac
import json
import logging
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.services.whatsapp import WhatsAppBotService

logger = logging.getLogger(__name__)
router = APIRouter()


def _verify_meta_signature(raw_body: bytes, signature_header: Optional[str]) -> bool:
    app_secret = settings.WHATSAPP_APP_SECRET
    if not app_secret:
        if settings.ENVIRONMENT == "production":
            logger.error("WHATSAPP_APP_SECRET is not configured in production; rejecting webhook.")
            return False
        return True

    if not signature_header or not signature_header.startswith("sha256="):
        return False

    expected = "sha256=" + hmac.new(
        app_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


async def _async_process_webhook_payload(payload: dict) -> None:
    async with AsyncSessionLocal() as db:
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value") or {}
                phone_number_id = (value.get("metadata") or {}).get("phone_number_id")
                messages = value.get("messages") or []
                if not phone_number_id or not messages:
                    continue

                for msg in messages:
                    try:
                        await WhatsAppBotService.process_incoming_message(msg, phone_number_id, db)
                    except Exception:
                        await db.rollback()
                        logger.exception(
                            "WhatsApp message processing failed (phone_number_id=%s, msg_id=%s)",
                            phone_number_id,
                            msg.get("id"),
                        )


# --- 1. Meta Webhook Handshake Verification Endpoint ---
@router.get("/webhook")
async def verify_whatsapp_webhook(
    mode: Optional[str] = Query(default=None, alias="hub.mode"),
    token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
):
    verify_token = settings.WHATSAPP_VERIFY_TOKEN
    if (
        mode == "subscribe"
        and verify_token
        and token
        and challenge is not None
        and hmac.compare_digest(token, verify_token)
    ):
        return PlainTextResponse(content=challenge)

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Verification token mismatch.",
    )


# --- 2. Non-Blocking Inbound Message Endpoint ---
@router.post("/webhook", status_code=status.HTTP_200_OK)
async def receive_whatsapp_message(
    request: Request,
    background_tasks: BackgroundTasks,
    x_hub_signature_256: Optional[str] = Header(default=None, alias="X-Hub-Signature-256"),
):
    raw_body = await request.body()
    if not _verify_meta_signature(raw_body, x_hub_signature_256):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid Meta webhook signature.",
        )

    try:
        payload = json.loads(raw_body or b"{}")
    except json.JSONDecodeError:
        return {"status": "ignored"}

    if "object" in payload and payload["object"] != "whatsapp_business_account":
        return {"status": "ignored"}

    background_tasks.add_task(_async_process_webhook_payload, payload)
    return {"status": "success"}