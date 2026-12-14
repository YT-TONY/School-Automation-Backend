# app/models/school.py

from __future__ import annotations
import uuid
import enum
from typing import TYPE_CHECKING, Optional, Dict, Any, List
from sqlalchemy import String, Integer, Boolean, DateTime, Enum, ForeignKey, func
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.core.database import Base

if TYPE_CHECKING:
    from app.models.user import User


class SchoolType(str, enum.Enum):
    DAY = "DAY"
    BOARDING = "BOARDING"
    MIXED = "MIXED"


class SettlementMode(str, enum.Enum):
    PER_BRANCH_SUBACCOUNT = "PER_BRANCH_SUBACCOUNT"
    GROUP_CENTRAL_ACCOUNT = "GROUP_CENTRAL_ACCOUNT"


# Package Tier -> Default Max Branch Quota (None = Unlimited)
TIER_BRANCH_QUOTAS: Dict[int, Optional[int]] = {
    1: 1,     # Tier 1: Single Campus Starter (₦150k)
    2: 1,     # Tier 2: Single Campus Full OS (₦1.5m)
    3: 3,     # Tier 2 Multi-Branch: 2–3 Campuses (₦2m–₦2.5m)
    4: 7,     # Enterprise: 4–7 Campuses (₦3m–₦5m)
    5: None,  # Large School Group: 8+ Campuses (Custom Quote)
}


class SchoolGroup(Base):
    """Top-level Proprietor / School Group Tenant."""
    __tablename__ = "school_groups"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    custom_domain: Mapped[Optional[str]] = mapped_column(String(255), unique=True, nullable=True, index=True)

    # Head Office / Group Location & Contact (reflected on Landing Portal & Consolidated Reports)
    head_office_address: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    city: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    state: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    country: Mapped[str] = mapped_column(String(100), default="Nigeria", nullable=False)
    contact_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    support_phone: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)

    # Package Tier & Branch Quota Enforcement
    # 1=Tier 1 Single, 2=Tier 2 Single, 3=Tier 2 Multi (3), 4=Enterprise (7), 5=Large Group (Unlimited)
    tier: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    max_branches: Mapped[Optional[int]] = mapped_column(Integer, default=1, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Group Paystack & Settlement Strategy
    settlement_mode: Mapped[SettlementMode] = mapped_column(
        Enum(SettlementMode, name="settlement_mode_enum"),
        default=SettlementMode.PER_BRANCH_SUBACCOUNT,
        nullable=False,
    )
    paystack_subaccount_code: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)

    # Group-Level Default Meta WhatsApp Cloud API Credentials
    whatsapp_phone_number_id: Mapped[Optional[str]] = mapped_column(String(100), unique=True, nullable=True, index=True)
    whatsapp_access_token: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    whatsapp_display_number: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)

    # Shared HIG Branding
    branding: Mapped[Dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {
            "primary_color": "#1E3A8A",
            "secondary_color": "#F59E0B",
            "background_color": "#F8FAFC",
            "logo_url": None,
            "favicon_url": None,
            "motto": None,
            "report_card_template": "standard_v1",
        },
    )

    # Group-Wide Operational Defaults
    settings: Mapped[Dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {
            "enable_whatsapp_bot": False,
            "allow_branch_whatsapp_override": True,
            "allow_parent_pin_purchase": True,
            "pass_mark_threshold": 50,
            "minimum_payment_percentage": 50,
            "result_release_fee_threshold": 100,
            "current_session": "2025/2026",
            "current_term": "First Term",
        },
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    # Relationships
    branches: Mapped[List["School"]] = relationship(
        "School", back_populates="school_group", cascade="all, delete-orphan"
    )
    users: Mapped[List["User"]] = relationship(
        "User", back_populates="school_group", cascade="all, delete-orphan"
    )

    @property
    def formatted_hq_location(self) -> Optional[str]:
        parts = [p for p in [self.head_office_address, self.city, self.state] if p]
        return ", ".join(parts) if parts else None


class School(Base):
    """Individual Physical Campus / Branch belonging to a SchoolGroup."""
    __tablename__ = "schools"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    school_group_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("school_groups.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    branch_name: Mapped[str] = mapped_column(String(150), default="Main Campus", nullable=False)
    branch_code: Mapped[str] = mapped_column(String(20), default="MAIN", nullable=False)
    is_head_office: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Campus Physical Location & Contact (reflected on Student Profiles, Receipts, WhatsApp & Switcher)
    branch_address: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    city: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    state: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    branch_phone: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    branch_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    subdomain: Mapped[Optional[str]] = mapped_column(String(100), unique=True, nullable=True, index=True)
    custom_domain: Mapped[Optional[str]] = mapped_column(String(255), unique=True, nullable=True, index=True)

    # Branch Paystack Routing Subaccount
    paystack_subaccount_code: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)

    # Optional Branch-Level Meta WhatsApp Cloud API Override (inherits from SchoolGroup if null)
    whatsapp_phone_number_id: Mapped[Optional[str]] = mapped_column(String(100), unique=True, nullable=True, index=True)
    whatsapp_access_token: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    whatsapp_display_number: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)

    # School Classification Type
    school_type: Mapped[SchoolType] = mapped_column(
        Enum(SchoolType, name="school_type_enum"), default=SchoolType.MIXED, nullable=False
    )

    # Tier Control (synced with SchoolGroup.tier for backward compatibility)
    tier: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Branch Branding (inherits logo/colors from SchoolGroup when keys are None)
    branding: Mapped[Dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {
            "primary_color": "#1E3A8A",
            "secondary_color": "#F59E0B",
            "background_color": "#F8FAFC",
            "logo_url": None,
            "favicon_url": None,
            "motto": None,
            "report_card_template": "standard_v1",
        },
    )

    # Branch Rule Configurations
    settings: Mapped[Dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {
            "enable_whatsapp_bot": False,
            "allow_parent_pin_purchase": True,
            "pass_mark_threshold": 50,
            "minimum_payment_percentage": 50,
            "result_release_fee_threshold": 100,
            "current_session": "2025/2026",
            "current_term": "First Term",
        },
    )

    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    # Relationships
    school_group: Mapped[Optional["SchoolGroup"]] = relationship("SchoolGroup", back_populates="branches")
    users: Mapped[List["User"]] = relationship("User", back_populates="school", cascade="all, delete-orphan")

    @property
    def full_branch_title(self) -> str:
        if self.branch_name and self.branch_name.lower() not in self.name.lower():
            return f"{self.name} — {self.branch_name}"
        return self.name

    @property
    def formatted_location(self) -> Optional[str]:
        parts = [p for p in [self.branch_address, self.city, self.state] if p]
        return ", ".join(parts) if parts else None

    def resolve_whatsapp_config(self) -> Dict[str, Any]:
        """Returns branch WhatsApp credentials if overridden, otherwise falls back to SchoolGroup."""
        group = self.school_group
        enabled = bool(
            (self.settings or {}).get("enable_whatsapp_bot")
            or (group and (group.settings or {}).get("enable_whatsapp_bot"))
        )
        if self.whatsapp_phone_number_id and self.whatsapp_access_token:
            return {
                "enabled": enabled,
                "source": "branch_override",
                "phone_number_id": self.whatsapp_phone_number_id,
                "access_token": self.whatsapp_access_token,
                "display_number": self.whatsapp_display_number or self.branch_phone,
                "branch_title": self.full_branch_title,
                "branch_location": self.formatted_location,
            }
        if group and group.whatsapp_phone_number_id and group.whatsapp_access_token:
            return {
                "enabled": enabled,
                "source": "group_default",
                "phone_number_id": group.whatsapp_phone_number_id,
                "access_token": group.whatsapp_access_token,
                "display_number": group.whatsapp_display_number or self.branch_phone or group.support_phone,
                "branch_title": self.full_branch_title,
                "branch_location": self.formatted_location,
            }
        return {
            "enabled": False,
            "source": "unconfigured",
            "phone_number_id": None,
            "access_token": None,
            "display_number": self.branch_phone,
            "branch_title": self.full_branch_title,
            "branch_location": self.formatted_location,
        }