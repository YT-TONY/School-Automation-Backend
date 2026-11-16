# app/models/invoice.py

import enum
import uuid
from sqlalchemy import String, Float, ForeignKey, DateTime, Enum, func, Index
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base

class InvoiceStatus(str, enum.Enum):
    UNPAID = "UNPAID"
    PARTIALLY_PAID = "PARTIALLY_PAID"
    PAID = "PAID"
    CANCELLED = "CANCELLED"

class Invoice(Base):
    __tablename__ = "invoices"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("schools.id", ondelete="CASCADE"), nullable=False, index=True)
    student_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("students.id", ondelete="CASCADE"), nullable=False, index=True)

    title: Mapped[str] = mapped_column(String(255), nullable=False)
    session: Mapped[str] = mapped_column(String(20), nullable=False)
    term: Mapped[str] = mapped_column(String(20), nullable=False)

    total_amount: Mapped[float] = mapped_column(Float, nullable=False)   # e.g., 200000.00
    amount_paid: Mapped[float] = mapped_column(Float, default=0.0, nullable=False) # Cumulative paid NGN
    
    status: Mapped[InvoiceStatus] = mapped_column(
        Enum(InvoiceStatus, name="invoicestatus"), default=InvoiceStatus.UNPAID, nullable=False, index=True
    )

    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    @property
    def balance_due(self) -> float:
        return max(0.0, self.total_amount - self.amount_paid)

    @property
    def percentage_paid(self) -> float:
        if self.total_amount <= 0:
            return 100.0
        return (self.amount_paid / self.total_amount) * 100.0

    __table_args__ = (
        Index("idx_invoice_student_session_term", "school_id", "student_id", "session", "term"),
    )