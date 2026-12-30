# app/schemas/school.py

import copy
import uuid
from typing import Any, Dict, List, Literal, Optional, Union
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import inspect as sa_inspect
from app.models.school import SchoolType

SurfaceStyle = Literal["classic", "soft", "liquid-glass"]
GlassTintStrength = Literal["subtle", "medium", "vivid"]
LoginHeroMode = Literal["hybrid", "bespoke-svg", "campus-photo"]
CustomPageBlockType = Literal[
    "RICH_TEXT",
    "SPLIT_MEDIA",
    "STATS_ROW",
    "CARDS_GRID",
    "GALLERY",
    "FAQ",
    "DOWNLOADS",
    "QUOTE",
    "CTA",
]


DEFAULT_INTRO_SITE_CONFIG: Dict[str, Any] = {
    "carouselIntervalMs": 5500,
    "heroSlides": [],
    "heroFloatingActions": [],
    "trustHighlights": [],
    "navLinks": [],
    "pillars": [],
    "missionQuote": None,
    "foundedYear": None,
    "mission": None,
    "vision": None,
    "aboutStats": [],
    "coreValues": [],
    "principalMessage": None,
    "leadership": [],
    "milestones": [],
    "quickTermDates": [],
    "events": [],
    "customPages": [],
    "mapEmbedUrl": None,
    "officeHours": None,
    "ctaBanner": None,
}

DEFAULT_ADMISSIONS_CONFIG: Dict[str, Any] = {
    "isOpen": False,
    "academicSession": "2025/2026",
    "applicationFormFee": 0,
    "ageAndEligibilityNote": None,
    "requiredDocuments": [],
    "steps": [],
    "feeSchedules": [],
    "optionalAddons": [],
    "assessmentSlots": [],
}

DEFAULT_WHITE_LABEL_BRANDING: Dict[str, Any] = {
    # Legacy / core keys
    "primary_color": "#1E3A8A",
    "secondary_color": "#F59E0B",
    "background_color": "#F8FAFC",
    "logo_url": None,
    "favicon_url": None,
    "motto": None,
    "report_card_template": "standard_v1",
    # CamelCase color aliases synced with primary_color / secondary_color
    "primaryColor": "#1E3A8A",
    "accentColor": "#F59E0B",
    # Dynamic UI & surface preset keys (frontend sync)
    "surfaceStyle": "soft",
    "glassTintStrength": "medium",
    "loginHeroMode": "hybrid",
    "loginShowcaseSvg": None,
    "loginHeadline": None,
    "loginSubtext": None,
    "hidePlatformCredit": False,
    "headlineColor": "#FFFFFF",
    "headlineAccentColor": None,
    "bodyTextColor": None,
    "mutedTextColor": None,
    "eyebrowColor": None,
    "footerTintColor": None,
    "skeletonBaseColor": None,
    "skeletonShimmerColor": None,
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
    "has_intro_website": False,
    "intro_site_config": DEFAULT_INTRO_SITE_CONFIG,
    "admissions_config": DEFAULT_ADMISSIONS_CONFIG,
}


def merge_white_label_dicts(
    defaults: Dict[str, Any],
    group_values: Optional[Dict[str, Any]],
    branch_values: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Read-time inheritance: Platform Defaults -> SchoolGroup -> Campus Overrides.
    Recursively merges nested dicts while ignoring None overrides on existing keys.
    """
    def _merge(base: Dict[str, Any], incoming: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        result = copy.deepcopy(base)
        if not incoming:
            return result
        for key, val in incoming.items():
            if isinstance(result.get(key), dict) and isinstance(val, dict):
                result[key] = _merge(result[key], val)
            elif val is not None or key not in result:
                result[key] = copy.deepcopy(val)
        return result

    return _merge(_merge(defaults, group_values), branch_values)


def normalize_branding_patch(branding_patch: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Keeps primary_color <-> primaryColor and secondary_color <-> accentColor synced on write.
    Leaves explicit None resets untouched when both sides of a pair are None.
    """
    patch = copy.deepcopy(branding_patch or {})

    if patch.get("primaryColor") is not None and patch.get("primary_color") is None:
        patch["primary_color"] = patch["primaryColor"]
    elif patch.get("primary_color") is not None and patch.get("primaryColor") is None:
        patch["primaryColor"] = patch["primary_color"]

    if patch.get("accentColor") is not None and patch.get("secondary_color") is None:
        patch["secondary_color"] = patch["accentColor"]
    elif patch.get("secondary_color") is not None and patch.get("accentColor") is None:
        patch["accentColor"] = patch["secondary_color"]

    return patch


def resolve_white_label_branding(
    group_values: Optional[Dict[str, Any]],
    branch_values: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Resolves branding with inheritance and keeps primaryColor/accentColor aligned
    with whichever key was actually set on the branch or group (never shadowed by defaults).
    """
    resolved = merge_white_label_dicts(
        DEFAULT_WHITE_LABEL_BRANDING,
        group_values,
        branch_values,
    )
    g = group_values or {}
    b = branch_values or {}

    primary = (
        b.get("primaryColor")
        or b.get("primary_color")
        or g.get("primaryColor")
        or g.get("primary_color")
        or resolved.get("primary_color")
        or "#1E3A8A"
    )
    accent = (
        b.get("accentColor")
        or b.get("secondary_color")
        or g.get("accentColor")
        or g.get("secondary_color")
        or resolved.get("secondary_color")
        or "#F59E0B"
    )

    resolved["primary_color"] = primary
    resolved["primaryColor"] = primary
    resolved["secondary_color"] = accent
    resolved["accentColor"] = accent
    return resolved


def apply_jsonb_patch(
    existing: Optional[Dict[str, Any]],
    patch: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Write-time deep merge for PATCH endpoints.
    Always returns a fresh dict so SQLAlchemy detects JSONB updates,
    and respects explicit None values so optional fields can be cleared.
    """
    result = copy.deepcopy(existing or {})
    if not patch:
        return result
    for key, val in patch.items():
        if isinstance(result.get(key), dict) and isinstance(val, dict):
            result[key] = apply_jsonb_patch(result[key], val)
        else:
            result[key] = copy.deepcopy(val)
    return result


# --- Intro Site CMS Sub-Schemas (extra="allow" prevents stripping evolving UI fields) ---

class _FlexModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class HeroSlide(_FlexModel):
    id: Optional[str] = None
    imageUrl: Optional[str] = None
    imageAlt: Optional[str] = None
    headline: Optional[str] = None
    highlightWords: Optional[Union[List[str], str]] = None
    accentLastWord: Optional[Union[bool, str]] = None
    subtext: Optional[str] = None
    ctaLabel: Optional[str] = None
    ctaHref: Optional[str] = None


class HeroActionLink(_FlexModel):
    label: Optional[str] = None
    href: Optional[str] = None


class LabelValueItem(_FlexModel):
    label: Optional[str] = None
    value: Optional[str] = None


class NavLinkItem(_FlexModel):
    label: Optional[str] = None
    href: Optional[str] = None
    children: Optional[List["NavLinkItem"]] = None


class PillarCard(_FlexModel):
    title: Optional[str] = None
    description: Optional[str] = None


class MissionQuote(_FlexModel):
    text: Optional[str] = None
    attribution: Optional[str] = None


class AboutStatItem(_FlexModel):
    value: Optional[str] = None
    label: Optional[str] = None


class CoreValueItem(_FlexModel):
    title: Optional[str] = None
    description: Optional[str] = None


class PrincipalMessage(_FlexModel):
    name: Optional[str] = None
    title: Optional[str] = None
    photoUrl: Optional[str] = None
    quote: Optional[str] = None
    body: Optional[str] = None


class LeadershipMember(_FlexModel):
    name: Optional[str] = None
    role: Optional[str] = None
    bio: Optional[str] = None
    photoUrl: Optional[str] = None


class MilestoneItem(_FlexModel):
    year: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None


class QuickTermDate(_FlexModel):
    label: Optional[str] = None
    dateLabel: Optional[str] = None


class SchoolEvent(_FlexModel):
    id: Optional[str] = None
    slug: Optional[str] = None
    title: Optional[str] = None
    category: Optional[str] = None
    dateIso: Optional[str] = None
    timeWindow: Optional[str] = None
    venue: Optional[str] = None
    summary: Optional[str] = None
    body: Optional[str] = None
    coverImage: Optional[str] = None
    galleryImages: Optional[List[str]] = None
    isFeatured: Optional[bool] = None


class CustomPageBlock(_FlexModel):
    type: Optional[CustomPageBlockType] = None


class CustomPageConfig(_FlexModel):
    slug: Optional[str] = None
    title: Optional[str] = None
    blocks: Optional[List[CustomPageBlock]] = None


class CtaBanner(_FlexModel):
    title: Optional[str] = None
    subtitle: Optional[str] = None
    buttonLabel: Optional[str] = None
    buttonHref: Optional[str] = None


NavLinkItem.model_rebuild()


class IntroSiteConfigPayload(_FlexModel):
    carouselIntervalMs: Optional[int] = Field(default=None, ge=1000, le=60000)
    heroSlides: Optional[List[HeroSlide]] = None
    heroFloatingActions: Optional[List[HeroActionLink]] = None
    trustHighlights: Optional[List[LabelValueItem]] = None
    navLinks: Optional[List[NavLinkItem]] = None
    pillars: Optional[List[PillarCard]] = None
    missionQuote: Optional[MissionQuote] = None
    foundedYear: Optional[str] = None
    mission: Optional[str] = None
    vision: Optional[str] = None
    aboutStats: Optional[List[AboutStatItem]] = None
    coreValues: Optional[List[CoreValueItem]] = None
    principalMessage: Optional[PrincipalMessage] = None
    leadership: Optional[List[LeadershipMember]] = None
    milestones: Optional[List[MilestoneItem]] = None
    quickTermDates: Optional[List[QuickTermDate]] = None
    events: Optional[List[SchoolEvent]] = None
    customPages: Optional[List[CustomPageConfig]] = None
    mapEmbedUrl: Optional[str] = None
    officeHours: Optional[str] = None
    ctaBanner: Optional[CtaBanner] = None


# --- Admissions Sub-Schemas ---

class AdmissionStep(_FlexModel):
    stepNumber: Optional[int] = None
    title: Optional[str] = None
    description: Optional[str] = None
    timeline: Optional[str] = None


class FeeScheduleItem(_FlexModel):
    classId: Optional[str] = None
    className: Optional[str] = None
    category: Optional[str] = None
    tuitionAndCompulsory: Optional[List[Dict[str, Any]]] = None
    boardingAvailable: Optional[bool] = None
    boardingFeePerTerm: Optional[float] = None


class OptionalAddon(_FlexModel):
    id: Optional[str] = None
    label: Optional[str] = None
    description: Optional[str] = None
    amount: Optional[float] = None
    frequency: Optional[str] = None


class AssessmentSlot(_FlexModel):
    id: Optional[str] = None
    dateLabel: Optional[str] = None
    isoDate: Optional[str] = None
    timeWindow: Optional[str] = None
    venue: Optional[str] = None
    seatsRemaining: Optional[int] = Field(default=None, ge=0)


class AdmissionsConfigPayload(_FlexModel):
    isOpen: Optional[bool] = None
    academicSession: Optional[str] = None
    applicationFormFee: Optional[float] = Field(default=None, ge=0)
    ageAndEligibilityNote: Optional[str] = None
    requiredDocuments: Optional[List[str]] = None
    steps: Optional[List[AdmissionStep]] = None
    feeSchedules: Optional[List[FeeScheduleItem]] = None
    optionalAddons: Optional[List[OptionalAddon]] = None
    assessmentSlots: Optional[List[AssessmentSlot]] = None


# --- Branding & Update Request Payloads ---

class WhiteLabelBrandingPayload(_FlexModel):
    primary_color: Optional[str] = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    primaryColor: Optional[str] = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    secondary_color: Optional[str] = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    accentColor: Optional[str] = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    background_color: Optional[str] = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    logo_url: Optional[str] = None
    favicon_url: Optional[str] = None
    motto: Optional[str] = None
    report_card_template: Optional[str] = None

    # Dynamic UI presets & surface tokens
    surfaceStyle: Optional[SurfaceStyle] = None
    glassTintStrength: Optional[GlassTintStrength] = None
    loginHeroMode: Optional[LoginHeroMode] = None
    loginShowcaseSvg: Optional[str] = None
    loginHeadline: Optional[str] = None
    loginSubtext: Optional[str] = None
    hidePlatformCredit: Optional[bool] = None
    headlineColor: Optional[str] = None
    headlineAccentColor: Optional[str] = None
    bodyTextColor: Optional[str] = None
    mutedTextColor: Optional[str] = None
    eyebrowColor: Optional[str] = None
    footerTintColor: Optional[str] = None
    skeletonBaseColor: Optional[str] = None
    skeletonShimmerColor: Optional[str] = None


def validate_settings_patch(settings_patch: Dict[str, Any]) -> Dict[str, Any]:
    """Validates known nested CMS/Admissions objects while leaving arbitrary operational keys intact."""
    cleaned = copy.deepcopy(settings_patch)
    if isinstance(cleaned.get("intro_site_config"), dict):
        cleaned["intro_site_config"] = IntroSiteConfigPayload(
            **cleaned["intro_site_config"]
        ).model_dump(exclude_unset=True)
    if isinstance(cleaned.get("admissions_config"), dict):
        cleaned["admissions_config"] = AdmissionsConfigPayload(
            **cleaned["admissions_config"]
        ).model_dump(exclude_unset=True)
    return cleaned


class SchoolWhiteLabelUpdateRequest(BaseModel):
    branding: Optional[WhiteLabelBrandingPayload] = None
    settings: Optional[Dict[str, Any]] = None
    intro_site_config: Optional[IntroSiteConfigPayload] = None
    admissions_config: Optional[AdmissionsConfigPayload] = None
    has_intro_website: Optional[bool] = None
    custom_domain: Optional[str] = None
    school_type: Optional[SchoolType] = None
    apply_to_all_branches: bool = Field(
        default=False,
        description="When true and called by TENANT_ADMIN or SUPER_ADMIN, syncs updates to the SchoolGroup and all campuses.",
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
    has_intro_website: bool = False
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

        resolved_branding = resolve_white_label_branding(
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
            "has_intro_website": bool(resolved_settings.get("has_intro_website", False)),
            "branding": resolved_branding,
            "settings": resolved_settings,
        }