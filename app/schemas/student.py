# app/schemas/student.py

import uuid
from typing import Optional
from pydantic import BaseModel, ConfigDict, EmailStr
from app.models.student import StudentStatus


class StudentCreate(BaseModel):
    first_name: str
    last_name: str
    middle_name: Optional[str] = None
    admission_number: Optional[str] = None   # Auto-generated with branch prefix if omitted: e.g. MAIN-NNADI482019
    student_email: Optional[EmailStr] = None # Used to generate student User login
    class_arm_id: Optional[uuid.UUID] = None
    photo_url: Optional[str] = None
    parent_phone: Optional[str] = None
    parent_email: Optional[EmailStr] = None


class StudentUpdate(BaseModel):
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    middle_name: Optional[str] = None
    class_arm_id: Optional[uuid.UUID] = None
    photo_url: Optional[str] = None
    parent_phone: Optional[str] = None
    parent_email: Optional[EmailStr] = None
    status: Optional[StudentStatus] = None


class StudentResponse(BaseModel):
    id: uuid.UUID
    school_id: uuid.UUID
    branch_name: Optional[str] = None
    branch_location: Optional[str] = None
    admission_number: str
    first_name: str
    last_name: str
    middle_name: Optional[str] = None
    full_name: str
    status: StudentStatus
    class_arm_id: Optional[uuid.UUID] = None
    photo_url: Optional[str] = None
    parent_phone: Optional[str] = None
    parent_email: Optional[str] = None
    generated_temp_password: Optional[str] = None  # Returned only on creation for admin distribution

    model_config = ConfigDict(from_attributes=True)