# app/schemas/parent.py

import uuid
from datetime import datetime
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, EmailStr, Field

class WardSummaryResponse(BaseModel):
    id: uuid.UUID
    admission_number: str
    first_name: str
    last_name: str
    full_name: str
    class_arm_name: Optional[str] = "Unassigned"
    photo_url: Optional[str] = None
    attendance_percentage: float = 98.0
    terminal_average: Optional[float] = None
    outstanding_fee_balance: float = 0.0

    class Config:
        from_attributes = True

class AddWardClaimRequest(BaseModel):
    admission_number: str = Field(..., description="Student Admission Number (e.g., BELLO482019)")
    relationship_type: str = Field(default="GUARDIAN", description="FATHER, MOTHER, or GUARDIAN")

class BatchInvoiceItem(BaseModel):
    student_id: uuid.UUID
    invoice_id: uuid.UUID
    title: str
    amount: float = Field(..., gt=0)

class BatchPaymentInitializeRequest(BaseModel):
    payer_email: EmailStr
    invoices: List[BatchInvoiceItem] = Field(..., min_items=1)

class ParentReceiptLedgerItem(BaseModel):
    id: uuid.UUID
    receipt_number: str
    batch_reference: Optional[str] = None
    student_id: Optional[uuid.UUID] = None
    student_name: Optional[str] = "General Payment"
    amount_paid: float
    items_summary: Dict[str, Any]
    issued_at: datetime
    pdf_download_url: str

    class Config:
        from_attributes = True