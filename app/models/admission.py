# app/models/admission.py

from __future__ import annotations
import enum
import uuid
from datetime import date
from typing import Any, Dict, List, Optional

from sqlalchemy import Date, DateTime, Enum, Float, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AdmissionAppointmentStatus(str, enum.Enum):
    BOOKED = "BOOKED"
    CONFIRMED = "CONFIRMED"
    ASSESSED = "ASSESSED"
    ADMITTED = "ADMITTED"
    CANCELLED = "CANCELLED"


class AdmissionAppointment(Base):
    __tablename__ = "admission_appointments"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("schools.id", ondelete="CASCADE"), nullable=False, index=True
    )
    school_group_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("school_groups.id", ondelete="SET NULL"), nullable=True, index=True
    )

    application_ref: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    academic_session: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)

    # Snapshot of the chosen assessment slot so future CMS edits never mutate historical bookings
    slot_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    slot_snapshot: Mapped[Dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)

    applicant_first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    applicant_last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    applicant_middle_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    target_class: Mapped[str] = mapped_column(String(100), nullable=False)
    boarding_preference: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    date_of_birth: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    gender: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    previous_school: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)

    parent_full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    parent_email: Mapped[str] = mapped_column(String(255), nullable=False)
    parent_phone: Mapped[str] = mapped_column(String(30), nullable=False)

    selected_addon_ids: Mapped[List[str]] = mapped_column(JSONB, nullable=False, default=list)
    estimated_fee_total: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    status: Mapped[AdmissionAppointmentStatus] = mapped_column(
        Enum(AdmissionAppointmentStatus, name="admission_appointment_status_enum"),
        default=AdmissionAppointmentStatus.BOOKED,
        nullable=False,
    )

    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("idx_admission_school_slot", "school_id", "slot_id"),
    )