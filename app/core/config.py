# app/core/config.py

from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "School Portal Platform"
    ENVIRONMENT: str = "development"

    SECRET_KEY: str
    DATABASE_URL: str
    REDIS_URL: str
    PAYSTACK_SECRET_KEY: str

    # Private S3 / Cloudflare R2 Storage (fill in before deployment)
    S3_ENDPOINT_URL: Optional[str] = None
    S3_REGION: str = "auto"
    S3_BUCKET_NAME: Optional[str] = None
    S3_ACCESS_KEY_ID: Optional[str] = None
    S3_SECRET_ACCESS_KEY: Optional[str] = None
    S3_PRESIGNED_URL_TTL_SECONDS: int = 900    # 15 min for Super Admin downloads
    S3_BOT_URL_TTL_SECONDS: int = 3600         # 1 hr for onboarding bot source/report URLs

    # Portal base domain used in activation & WhatsApp template links
    PORTAL_BASE_DOMAIN: str = "nixora.ng"

    # Standalone Onboarding Bot Connector (Excel parsing & DB accounts ONLY — no Meta API)
    BACKEND_PUBLIC_BASE_URL: str = "http://localhost:8000"
    ONBOARDING_BOT_WEBHOOK_URL: Optional[str] = None
    ONBOARDING_BOT_HMAC_SECRET: Optional[str] = None
    MAX_IMPORT_FILE_SIZE_MB: int = 25

    # Meta WhatsApp Cloud API (per-school tokens & phone_number_ids live in PostgreSQL)
    WHATSAPP_VERIFY_TOKEN: Optional[str] = None
    WHATSAPP_APP_SECRET: Optional[str] = None
    WHATSAPP_GRAPH_API_VERSION: str = "v19.0"
    WHATSAPP_TEMPLATE_ONBOARDING_INVITE: str = "nexora_account_activation"
    WHATSAPP_TEMPLATE_PAYMENT_RECEIPT: str = "nexora_payment_receipt"
    WHATSAPP_TEMPLATE_LANGUAGE: str = "en_US"  # Must match the exact code chosen in Meta Manager
    WHATSAPP_DISPATCH_DELAY_SECONDS: float = 0.08

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()