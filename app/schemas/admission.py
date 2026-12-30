# app/schemas/admission.py

import uuid
from datetime import date, datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from app.models.admission import AdmissionAppointmentStatus


class AdmissionAppointmentCreate(BaseModel):
    slot_id: str = Field(..., min_length=1, max_length=100)
    applicant_first_name: str = Field(..., min_length=1, max_length=100)
    applicant_last_name: str = Field(..., min_length=1, max_length=100)
    applicant_middle_name: Optional[str] = Field(default=None, max_length=100)
    target_class: str = Field(..., min_length=1, max_length=100)
    boarding_preference: Optional[str] = Field(default=None, max_length=30)
    date_of_birth: Optional[date] = None
    gender: Optional[str] = Field(default=None, max_length=30)
    previous_school: Optional[str] = Field(default=None, max_length=200)
    parent_full_name: str = Field(..., min_length=1, max_length=200)
    parent_email: EmailStr
    parent_phone: str = Field(..., min_length=7, max_length=30)
    selected_addon_ids: List[str] = Field(default_factory=list)
    estimated_fee_total: Optional[float] = Field(default=None, ge=0)
    notes: Optional[str] = None


class AdmissionAppointmentStatusUpdate(BaseModel):
    status: AdmissionAppointmentStatus


class AdmissionAppointmentResponse(BaseModel):
    id: uuid.UUID
    school_id: uuid.UUID
    application_ref: str
    academic_session: Optional[str] = None
    slot_id: str
    slot_snapshot: Dict[str, Any]
    seats_remaining: Optional[int] = None
    applicant_first_name: str
    applicant_last_name: str
    applicant_middle_name: Optional[str] = None
    target_class: str
    boarding_preference: Optional[str] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    previous_school: Optional[str] = None
    parent_full_name: str
    parent_email: EmailStr
    parent_phone: str
    selected_addon_ids: List[str]
    estimated_fee_total: Optional[float] = None
    notes: Optional[str] = None
    status: AdmissionAppointmentStatus
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)