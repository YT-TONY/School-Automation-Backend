# app/schemas/school.py

import uuid
from typing import Any, Dict, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import inspect as sa_inspect
from app.models.school import SchoolType


DEFAULT_WHITE_LABEL_BRANDING: Dict[str, Any] = {
    "primary_color": "#1E3A8A",
    "secondary_color": "#F59E0B",
    "background_color": "#F8FAFC",
    "logo_url": None,
    "favicon_url": None,
    "motto": None,
    "report_card_template": "standard_v1",
}

DEFAULT_WHITE_LABEL_SETTINGS: Dict[str, Any] = {
    "enable_whatsapp_bot": False,
    "allow_branch_whatsapp_override": True,
    "allow_parent_pin_purchase": True,
    "pass_mark_threshold": 50,
    "minimum_payment_percentage": 50,
    "result_release_fee_threshold": 100,
    "current_session": "2025/2026",
    "current_term": "First Term",
}


def merge_white_label_dicts(
    defaults: Dict[str, Any],
    group_values: Optional[Dict[str, Any]],
    branch_values: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Layers Platform Defaults -> SchoolGroup Brand/Settings -> Campus Overrides (ignoring None overrides)."""
    resolved = dict(defaults)
    if group_values:
        for key, val in group_values.items():
            if val is not None or key not in resolved:
                resolved[key] = val
    if branch_values:
        for key, val in branch_values.items():
            if val is not None or key not in resolved:
                resolved[key] = val
    return resolved


class WhiteLabelBrandingPayload(BaseModel):
    primary_color: Optional[str] = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    secondary_color: Optional[str] = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    background_color: Optional[str] = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    logo_url: Optional[str] = None
    favicon_url: Optional[str] = None
    motto: Optional[str] = None
    report_card_template: Optional[str] = None

    model_config = ConfigDict(extra="allow")


class SchoolWhiteLabelUpdateRequest(BaseModel):
    branding: Optional[WhiteLabelBrandingPayload] = None
    settings: Optional[Dict[str, Any]] = None
    custom_domain: Optional[str] = None
    school_type: Optional[SchoolType] = None
    apply_to_all_branches: bool = Field(
        default=False,
        description="When true and called by TENANT_ADMIN, syncs branding/settings to the SchoolGroup and all campuses.",
    )


class SchoolConfigResponse(BaseModel):
    id: uuid.UUID
    school_group_id: Optional[uuid.UUID] = None
    name: str
    branch_name: str = "Main Campus"
    branch_code: str = "MAIN"
    full_branch_title: Optional[str] = None
    is_head_office: bool = True

    # Campus Location & Contact
    branch_address: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    formatted_location: Optional[str] = None
    branch_phone: Optional[str] = None
    branch_email: Optional[str] = None

    # Parent School Group HQ Location & Package Quota
    head_office_address: Optional[str] = None
    formatted_hq_location: Optional[str] = None
    max_branches: Optional[int] = None

    # Resolved WhatsApp Status (Group Default vs. Branch Override)
    whatsapp_status: Optional[str] = None
    whatsapp_display_number: Optional[str] = None

    # White-Label Domain, Theme & Rule Configuration
    slug: str
    subdomain: Optional[str] = None
    custom_domain: Optional[str] = None
    school_type: SchoolType = SchoolType.MIXED
    tier: int
    branding: Dict[str, Any]
    settings: Dict[str, Any]

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="before")
    @classmethod
    def enrich_from_school_orm(cls, data: Any) -> Any:
        if isinstance(data, dict) or not hasattr(data, "resolve_whatsapp_config"):
            return data

        unloaded = sa_inspect(data).unloaded
        group = None if "school_group" in unloaded else getattr(data, "school_group", None)

        resolved_branding = merge_white_label_dicts(
            DEFAULT_WHITE_LABEL_BRANDING,
            group.branding if group else None,
            data.branding,
        )
        resolved_settings = merge_white_label_dicts(
            DEFAULT_WHITE_LABEL_SETTINGS,
            group.settings if group else None,
            data.settings,
        )

        wa_cfg = data.resolve_whatsapp_config() if group is not None else {
            "source": "branch_override" if getattr(data, "whatsapp_phone_number_id", None) else "unconfigured",
            "display_number": getattr(data, "whatsapp_display_number", None) or getattr(data, "branch_phone", None),
        }

        return {
            "id": data.id,
            "school_group_id": data.school_group_id,
            "name": data.name,
            "branch_name": data.branch_name,
            "branch_code": data.branch_code,
            "full_branch_title": data.full_branch_title,
            "is_head_office": data.is_head_office,
            "branch_address": data.branch_address,
            "city": data.city,
            "state": data.state,
            "formatted_location": data.formatted_location,
            "branch_phone": data.branch_phone,
            "branch_email": data.branch_email,
            "head_office_address": group.head_office_address if group else data.branch_address,
            "formatted_hq_location": group.formatted_hq_location if group else data.formatted_location,
            "max_branches": group.max_branches if group else 1,
            "whatsapp_status": wa_cfg["source"],
            "whatsapp_display_number": wa_cfg["display_number"],
            "slug": data.slug,
            "subdomain": data.subdomain,
            "custom_domain": data.custom_domain or (group.custom_domain if group else None),
            "school_type": getattr(data, "school_type", SchoolType.MIXED) or SchoolType.MIXED,
            "tier": data.tier,
            "branding": resolved_branding,
            "settings": resolved_settings,
        }