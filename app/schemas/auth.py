# app/schemas/auth.py

import uuid
from typing import Optional
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from app.models.user import UserRole


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: uuid.UUID
    email: EmailStr
    role: str
    school_group_id: Optional[uuid.UUID] = None
    school_id: Optional[uuid.UUID] = None
    must_change_password: bool = False


class UserResponse(BaseModel):
    id: uuid.UUID
    school_group_id: Optional[uuid.UUID] = None
    school_id: Optional[uuid.UUID] = None
    email: EmailStr
    full_name: str
    phone_number: Optional[str] = None
    staff_title: Optional[str] = None
    role: UserRole
    is_active: bool
    must_change_password: bool = False

    model_config = ConfigDict(from_attributes=True)


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(..., min_length=8, max_length=128)


class ChangePasswordResponse(BaseModel):
    message: str
    must_change_password: bool = False