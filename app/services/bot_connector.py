# app/services/bot_connector.py

import hashlib
import hmac
import json
from typing import Any, Dict, Optional, Tuple

import httpx
from fastapi import HTTPException, status

from app.core.config import settings


def compute_bot_signature(raw_body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_bot_signature(raw_body: bytes, signature_header: Optional[str]) -> None:
    if not settings.ONBOARDING_BOT_HMAC_SECRET:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ONBOARDING_BOT_HMAC_SECRET is not configured on the backend.",
        )
    if not signature_header or not signature_header.startswith("sha256="):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed X-Bot-Signature header.",
        )

    expected = compute_bot_signature(raw_body, settings.ONBOARDING_BOT_HMAC_SECRET)
    if not hmac.compare_digest(expected, signature_header.strip()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid X-Bot-Signature.",
        )


async def dispatch_bot_webhook(
    app_state: Any,
    target_url: Optional[str],
    event_name: str,
    payload: Dict[str, Any],
    hmac_secret: Optional[str] = None,
) -> Tuple[bool, Optional[int], Optional[str]]:
    """
    Sends a signed JSON webhook to the onboarding bot or WhatsApp Service.
    Never raises unhandled network exceptions so jobs remain recoverable via retry.
    """
    secret = hmac_secret or settings.ONBOARDING_BOT_HMAC_SECRET
    if not target_url:
        return False, None, f"Webhook URL is not configured for event '{event_name}'; delivery deferred."
    if not secret:
        return False, None, f"HMAC secret is not configured for event '{event_name}'; delivery deferred."

    raw_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Bot-Event": event_name,
        "X-Bot-Signature": compute_bot_signature(raw_bytes, secret),
    }

    shared_client: Optional[httpx.AsyncClient] = getattr(app_state, "http_client", None)
    try:
        if shared_client is not None:
            res = await shared_client.post(target_url, content=raw_bytes, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                res = await client.post(target_url, content=raw_bytes, headers=headers)

        if 200 <= res.status_code < 300:
            return True, res.status_code, None
        return False, res.status_code, f"Webhook returned HTTP {res.status_code}: {res.text[:250]}"
    except httpx.HTTPError as exc:
        return False, None, f"Failed to reach webhook target: {exc}"