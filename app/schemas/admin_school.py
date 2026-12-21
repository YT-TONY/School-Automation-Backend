# app/schemas/admin_school.py

import uuid
from datetime import datetime
from typing import Dict, Any, Optional
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from app.models.school import SchoolType, SettlementMode
from app.schemas.school import (
    AdmissionsConfigPayload,
    IntroSiteConfigPayload,
    WhiteLabelBrandingPayload,
)


class SchoolOnboardCreate(BaseModel):
    name: str                                    # e.g. "St. Gregory's College"
    slug: str                                    # e.g. "stgregory"
    subdomain: Optional[str] = None              # e.g. "stgregory"
    custom_domain: Optional[str] = None          # e.g. "stgregoryscollege.com"
    tier: int = 1                                # 1=T1 Single, 2=T2 Single, 3=T2 Multi, 4=Enterprise, 5=Large Group
    max_branches: Optional[int] = None           # Auto-inferred from tier if omitted

    # Group HQ & Initial Branch Location Details
    head_office_address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: str = "Nigeria"
    branch_name: str = "Main Campus"
    branch_code: str = "MAIN"
    branch_phone: Optional[str] = None
    settlement_mode: SettlementMode = SettlementMode.PER_BRANCH_SUBACCOUNT

    branding: Optional[Dict[str, Any]] = None
    settings: Optional[Dict[str, Any]] = None
    has_intro_website: bool = False

    # Primary Tenant / School Admin Credentials
    admin_email: EmailStr
    admin_full_name: str
    admin_password: str
    admin_phone: Optional[str] = None
    admin_title: Optional[str] = None


class SchoolOnboardResponse(BaseModel):
    school_group_id: uuid.UUID
    school_id: uuid.UUID
    school_name: str
    branch_name: str
    branch_code: str
    formatted_location: Optional[str] = None
    tier: int
    max_branches: Optional[int]
    slug: str
    subdomain: Optional[str]
    custom_domain: Optional[str]
    admin_user_id: uuid.UUID
    admin_role: str
    admin_email: EmailStr
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AdminSchoolListItem(BaseModel):
    id: uuid.UUID
    school_group_id: Optional[uuid.UUID] = None
    name: str
    branch_name: str
    branch_code: str
    is_head_office: bool
    slug: str
    subdomain: Optional[str] = None
    custom_domain: Optional[str] = None
    tier: int
    max_branches: Optional[int] = None
    is_active: bool
    status: str
    has_intro_website: bool = False
    formatted_location: Optional[str] = None
    branding: Dict[str, Any]
    settings: Dict[str, Any]
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AdminSchoolConfigUpdateRequest(BaseModel):
    branding: Optional[WhiteLabelBrandingPayload] = None
    settings: Optional[Dict[str, Any]] = None
    intro_site_config: Optional[IntroSiteConfigPayload] = None
    admissions_config: Optional[AdmissionsConfigPayload] = None
    has_intro_website: Optional[bool] = None
    custom_domain: Optional[str] = None
    school_type: Optional[SchoolType] = None
    is_active: Optional[bool] = None
    apply_to_all_branches: bool = Field(
        default=False,
        description="When true, propagates branding/settings updates to the SchoolGroup and all sibling branches.",
    )