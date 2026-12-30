# app/schemas/onboarding_job.py

import uuid
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field

from app.models.onboarding_job import OnboardingHandoffStatus, OnboardingJobStatus


class OnboardingJobResponse(BaseModel):
    job_id: uuid.UUID
    school_id: uuid.UUID
    school_group_id: Optional[uuid.UUID] = None
    branch_id: Optional[uuid.UUID] = None
    uploaded_by: Optional[uuid.UUID] = None

    file_name: str
    file_size_bytes: int
    column_mapping: Dict[str, str]
    auto_create_classes: bool

    status: OnboardingJobStatus
    handoff_status: OnboardingHandoffStatus
    handoff_dispatched_at: Optional[datetime] = None

    total_rows: int
    processed_rows: int
    created_students: int
    updated_students: int
    created_parents: int
    linked_siblings: int
    failed_count: int

    # Fresh short-lived presigned download URLs (never public links)
    error_report_url: Optional[str] = None
    slips_csv_url: Optional[str] = None
    unactivated_xlsx_url: Optional[str] = None

    preview_summary: Optional[Dict[str, Any]] = None
    summary_metadata: Optional[Dict[str, Any]] = None
    webhook_delivered: bool
    webhook_last_status_code: Optional[int] = None
    error_message: Optional[str] = None

    created_at: datetime
    updated_at: datetime
    completed_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class BotJobProgressUpdate(BaseModel):
    status: Optional[OnboardingJobStatus] = None
    total_rows: Optional[int] = Field(default=None, ge=0)
    processed_rows: Optional[int] = Field(default=None, ge=0)
    created_students: Optional[int] = Field(default=None, ge=0)
    updated_students: Optional[int] = Field(default=None, ge=0)
    created_parents: Optional[int] = Field(default=None, ge=0)
    linked_siblings: Optional[int] = Field(default=None, ge=0)
    failed_count: Optional[int] = Field(default=None, ge=0)
    error_report_url: Optional[str] = None    # Private S3/R2 key for failed_rows.csv
    slips_csv_key: Optional[str] = None       # Private S3/R2 key for slips.csv
    preview_summary: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    summary_metadata: Optional[Dict[str, Any]] = None


class BotRecipientItem(BaseModel):
    user_id: uuid.UUID
    role: Literal["PARENT", "STUDENT"]
    full_name: str = Field(..., min_length=1, max_length=255)
    phone: Optional[str] = Field(default=None, max_length=30)
    login_id: str = Field(..., min_length=1, max_length=255)
    ward_names: List[str] = Field(default_factory=list)


class BotRecipientsBatchRequest(BaseModel):
    recipients: List[BotRecipientItem] = Field(..., min_length=1, max_length=500)


class BotRefreshUrlsResponse(BaseModel):
    job_id: uuid.UUID
    file_s3_key: str
    file_download_url: str
    error_report_key: str
    error_report_upload_url: str
    slips_csv_key: str
    slips_csv_upload_url: str
    expires_in_seconds: int


class PtaActivationLinkResponse(BaseModel):
    job_id: uuid.UUID
    school_id: uuid.UUID
    school_name: str
    pta_activation_url: str
    suggested_message: str
    total_recipients: int
    activated_count: int
    pending_activation_count: int
    temp_password_issued_count: int


class UnactivatedExportRequest(BaseModel):
    role_filter: Optional[Literal["PARENT", "STUDENT"]] = None
    include_already_issued: bool = Field(
        default=False,
        description="If false, skips users who already had a temp password generated in a previous follow-up sheet.",
    )
    limit: int = Field(default=500, ge=1, le=2000)


class UnactivatedExportResponse(BaseModel):
    job_id: uuid.UUID
    exported_count: int
    skipped_already_activated: int
    download_url: Optional[str] = None
    expires_in_seconds: int
    file_name: Optional[str] = None
    note: str

class WhatsAppHandoffRequest(BaseModel):
    mode: Literal["activation_links", "unactivated_only"] = "activation_links"
    role_filter: Optional[Literal["PARENT", "STUDENT"]] = "PARENT"
    include_already_handed_off: bool = False
    activation_token_ttl_days: int = Field(default=14, ge=1, le=30)
    template_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    language_code: Optional[str] = Field(default=None, min_length=2, max_length=15)


class WhatsAppHandoffResponse(BaseModel):
    job_id: uuid.UUID
    school_id: uuid.UUID
    handoff_status: OnboardingHandoffStatus
    queued_count: int
    template_name: str
    language_code: str
    message: str