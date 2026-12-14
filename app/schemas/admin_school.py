# app/schemas/admin_school.py

import uuid
from datetime import datetime
from typing import Dict, Any, Optional
from pydantic import BaseModel, ConfigDict, EmailStr
from app.models.school import SettlementMode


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