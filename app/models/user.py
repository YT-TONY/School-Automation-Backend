# app/models/user.py

from __future__ import annotations
import uuid
import enum
from typing import TYPE_CHECKING, Optional
from sqlalchemy import String, Boolean, DateTime, Enum, ForeignKey, func, Index, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.core.database import Base

if TYPE_CHECKING:
    from app.models.school import School, SchoolGroup


class UserRole(str, enum.Enum):
    SUPER_ADMIN = "SUPER_ADMIN"                         # Nexoraa Platform Owner
    TENANT_ADMIN = "TENANT_ADMIN"                       # School Group Proprietor / Central Admin
    GROUP_BURSAR = "GROUP_BURSAR"                       # Consolidated Group Financial Controller
    SCHOOL_ADMIN = "SCHOOL_ADMIN"                       # Single-Campus / Legacy Branch Admin
    BRANCH_ADMIN = "BRANCH_ADMIN"                       # Campus Administrator
    PRINCIPAL = "PRINCIPAL"                             # Campus Principal (multiple allowed per branch)
    VICE_PRINCIPAL_ACADEMIC = "VICE_PRINCIPAL_ACADEMIC" # Branch VP Academic
    VICE_PRINCIPAL_ADMIN = "VICE_PRINCIPAL_ADMIN"       # Branch VP Admin
    EXAM_OFFICER = "EXAM_OFFICER"                       # Branch Exam Officer
    TEACHER = "TEACHER"                                 # Branch Subject Teacher
    FORM_TEACHER = "FORM_TEACHER"                       # Branch Class / Form Teacher
    BURSAR = "BURSAR"                                   # Branch Bursar
    STUDENT = "STUDENT"                                 # Branch Student
    PARENT = "PARENT"                                   # Group-Wide Parent (wards across any branch)


GROUP_SCOPED_ROLES = {UserRole.TENANT_ADMIN, UserRole.GROUP_BURSAR, UserRole.PARENT}
BRANCH_LEADERSHIP_ROLES = {UserRole.SCHOOL_ADMIN, UserRole.BRANCH_ADMIN, UserRole.PRINCIPAL}


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    school_group_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("school_groups.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    # Required for branch-bound staff/students; NULL for SUPER_ADMIN, TENANT_ADMIN, GROUP_BURSAR, PARENT
    school_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("schools.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    phone_number: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    # Distinguishes multiple Principals/Admins on a branch (e.g., "Principal (Senior Secondary)", "Head of Primary")
    staff_title: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)

    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, name="user_role_enum"), nullable=False, default=UserRole.TEACHER
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )

    # Branch-Scoped Dynamic Admin Toggleable Permission Flags (apply strictly to user.school_id)
    is_exam_officer: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_class_teacher: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_enroll_students: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_manage_fees: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    can_approve_results: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    school_group: Mapped[Optional["SchoolGroup"]] = relationship("SchoolGroup", back_populates="users")
    school: Mapped[Optional["School"]] = relationship("School", back_populates="users")

    __table_args__ = (
        Index("idx_user_school_email", "school_id", "email", unique=True),
        Index(
            "idx_user_group_email",
            "school_group_id",
            "email",
            unique=True,
            postgresql_where=text("school_id IS NULL"),
        ),
    )