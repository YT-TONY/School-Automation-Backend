# app/schemas/group.py

import uuid
from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, EmailStr
from app.models.school import SchoolType, SettlementMode
from app.models.user import UserRole


class BranchPrincipalSummary(BaseModel):
    id: uuid.UUID
    full_name: str
    email: str
    phone_number: Optional[str] = None
    role: str
    staff_title: Optional[str] = None
    is_active: bool

    model_config = ConfigDict(from_attributes=True)


class BranchSummaryResponse(BaseModel):
    id: uuid.UUID
    school_group_id: Optional[uuid.UUID]
    name: str
    branch_name: str
    branch_code: str
    is_head_office: bool
    branch_address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    formatted_location: Optional[str] = None
    branch_phone: Optional[str] = None
    branch_email: Optional[str] = None
    slug: str
    subdomain: Optional[str] = None
    school_type: SchoolType
    is_active: bool
    has_paystack_subaccount: bool
    whatsapp_status: str
    whatsapp_display_number: Optional[str] = None
    student_count: int = 0
    staff_count: int = 0
    total_revenue_collected: float = 0.0
    principals: List[BranchPrincipalSummary] = []
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class BranchCreateRequest(BaseModel):
    branch_name: str                             # e.g. "Gwarinpa Campus"
    branch_code: str                             # e.g. "GWA"
    slug: str                                    # e.g. "stgregory-gwarinpa"
    subdomain: Optional[str] = None
    school_type: SchoolType = SchoolType.MIXED
    branch_address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    branch_phone: Optional[str] = None
    branch_email: Optional[EmailStr] = None
    paystack_subaccount_code: Optional[str] = None

    # Optional Initial Branch Principal / Admin Credentials
    principal_email: Optional[EmailStr] = None
    principal_full_name: Optional[str] = None
    principal_password: Optional[str] = None
    principal_phone: Optional[str] = None
    principal_title: str = "Campus Principal"
    principal_role: UserRole = UserRole.PRINCIPAL


class BranchUpdateRequest(BaseModel):
    branch_name: Optional[str] = None
    branch_code: Optional[str] = None
    branch_address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    branch_phone: Optional[str] = None
    branch_email: Optional[EmailStr] = None
    paystack_subaccount_code: Optional[str] = None
    whatsapp_phone_number_id: Optional[str] = None
    whatsapp_access_token: Optional[str] = None
    whatsapp_display_number: Optional[str] = None
    is_active: Optional[bool] = None


class AppointPrincipalRequest(BaseModel):
    email: EmailStr
    full_name: str
    password: str
    phone_number: Optional[str] = None
    staff_title: str = "Campus Principal"       # e.g. "Principal (Junior Secondary)", "Head of Primary"
    role: UserRole = UserRole.PRINCIPAL         # PRINCIPAL or BRANCH_ADMIN


class StudentTransferRequest(BaseModel):
    target_branch_id: uuid.UUID
    target_class_arm_id: uuid.UUID
    reason: Optional[str] = None


class GroupOverviewResponse(BaseModel):
    group_id: uuid.UUID
    group_name: str
    slug: str
    head_office_address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    formatted_hq_location: Optional[str] = None
    tier: int
    max_branches: Optional[int]
    branches_used: int
    settlement_mode: SettlementMode
    total_students: int
    total_staff: int
    total_billed: float
    total_collected: float
    total_outstanding: float
    branches: List[BranchSummaryResponse]