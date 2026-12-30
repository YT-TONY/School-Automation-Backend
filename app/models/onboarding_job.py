# app/models/onboarding_job.py

from __future__ import annotations
import enum
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class OnboardingJobStatus(str, enum.Enum):
    PENDING = "PENDING"
    VALIDATING = "VALIDATING"
    READY = "READY"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_ERRORS = "COMPLETED_WITH_ERRORS"
    FAILED = "FAILED"


class OnboardingHandoffStatus(str, enum.Enum):
    NOT_SENT = "NOT_SENT"
    READY_FOR_DISPATCH = "READY_FOR_DISPATCH"
    DISPATCHED = "DISPATCHED"


class OnboardingRecipientStatus(str, enum.Enum):
    PENDING_ACTIVATION = "PENDING_ACTIVATION"
    ACTIVATED = "ACTIVATED"
    TEMP_PASSWORD_ISSUED = "TEMP_PASSWORD_ISSUED"
    HANDED_OFF = "HANDED_OFF"


class OnboardingJob(Base):
    __tablename__ = "onboarding_jobs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("schools.id", ondelete="CASCADE"), nullable=False, index=True
    )
    school_group_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("school_groups.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Kept nullable for multi-branch compatibility; mirrors school_id when targeting a specific branch
    branch_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)
    uploaded_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    # Uploaded source spreadsheet (private S3/R2 object key, never a public URL)
    file_name: Mapped[str] = mapped_column(Text, nullable=False)
    file_url: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)

    # Generated artifact keys in the same private S3/R2 bucket
    error_report_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)       # failed_rows.csv key
    slips_csv_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)          # printable slips fallback key
    unactivated_xlsx_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)   # follow-up temp-password .xlsx key

    # Import settings passed to the standalone onboarding worker
    column_mapping: Mapped[Dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    auto_create_classes: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    status: Mapped[OnboardingJobStatus] = mapped_column(
        Enum(OnboardingJobStatus, name="onboarding_job_status_enum"),
        default=OnboardingJobStatus.PENDING,
        nullable=False,
        index=True,
    )
    handoff_status: Mapped[OnboardingHandoffStatus] = mapped_column(
        Enum(OnboardingHandoffStatus, name="onboarding_handoff_status_enum"),
        default=OnboardingHandoffStatus.NOT_SENT,
        nullable=False,
        index=True,
    )
    handoff_dispatched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    # Progress counters matching onboarding spec
    total_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    processed_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_students: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_students: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_parents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    linked_siblings: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Dry-run summary & connector diagnostics
    preview_summary: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    summary_metadata: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    webhook_delivered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    webhook_last_status_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class OnboardingJobRecipient(Base):
    """
    Tracks which User accounts were created/linked by a specific onboarding job
    so Phase 2 (unactivated users Excel export) and WhatsApp handoff can target
    only the right batch. NEVER stores plaintext passwords or raw tokens.
    """
    __tablename__ = "onboarding_job_recipients"
    __table_args__ = (
        UniqueConstraint("job_id", "user_id", name="uq_onboarding_job_recipient"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("onboarding_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    school_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("schools.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    role: Mapped[str] = mapped_column(String(20), nullable=False)  # "PARENT" | "STUDENT"
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    login_id: Mapped[str] = mapped_column(String(255), nullable=False)
    ward_names: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)

    activation_status: Mapped[OnboardingRecipientStatus] = mapped_column(
        Enum(OnboardingRecipientStatus, name="onboarding_recipient_status_enum"),
        default=OnboardingRecipientStatus.PENDING_ACTIVATION,
        nullable=False,
        index=True,
    )
    temp_password_issued_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    handoff_dispatched_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)