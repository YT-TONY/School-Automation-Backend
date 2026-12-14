# app/models/parent.py

import uuid
from typing import TYPE_CHECKING
from sqlalchemy import String, ForeignKey, DateTime, func, Index
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.core.database import Base

if TYPE_CHECKING:
    from app.models.school import School
    from app.models.user import User
    from app.models.student import Student


class ParentStudentLink(Base):
    __tablename__ = "parent_student_links"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Stores the ward's specific branch/campus school_id
    school_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("schools.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    student_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True)

    relationship_type: Mapped[str] = mapped_column(String(50), default="GUARDIAN", nullable=False)  # FATHER, MOTHER, GUARDIAN
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Relationships
    school: Mapped["School"] = relationship("School", foreign_keys=[school_id])
    parent: Mapped["User"] = relationship("User", foreign_keys=[parent_id])
    student: Mapped["Student"] = relationship("Student", foreign_keys=[student_id])

    __table_args__ = (
        Index("idx_parent_student_unique", "school_id", "parent_id", "student_id", unique=True),
    )