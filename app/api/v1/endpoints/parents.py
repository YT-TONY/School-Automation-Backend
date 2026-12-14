# app/api/v1/endpoints/parents.py

import uuid
from typing import Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.database import get_db
from app.core.security import require_roles
from app.core.tenant import require_tenant_id
from app.models.parent import ParentStudentLink
from app.models.payment import PaymentReceipt, PaymentTransaction
from app.models.school import School
from app.models.student import Student
from app.models.user import User, UserRole
from app.schemas.parent import AddWardClaimRequest, ParentReceiptLedgerItem, WardSummaryResponse

router = APIRouter()


async def _resolve_group_branches(
    tenant_id: uuid.UUID,
    current_user: User,
    db: AsyncSession,
) -> Dict[uuid.UUID, School]:
    """Resolves all campuses in the parent's school group so wards across multiple branches load together."""
    school_res = await db.execute(select(School).where(School.id == tenant_id))
    active_school = school_res.scalars().first()
    if not active_school:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Campus not found.")

    group_id = current_user.school_group_id or active_school.school_group_id
    if group_id:
        branches_res = await db.execute(select(School).where(School.school_group_id == group_id))
        branches = branches_res.scalars().all()
        if branches:
            return {b.id: b for b in branches}

    return {active_school.id: active_school}


# --- 1. Get All Linked Wards Across All Branches in the School Group ---
@router.get("/wards", response_model=List[WardSummaryResponse])
async def get_parent_wards(
    tenant_id: uuid.UUID = Depends(require_tenant_id),
    current_user: User = Depends(require_roles([UserRole.PARENT])),
    db: AsyncSession = Depends(get_db)
):
    branch_map = await _resolve_group_branches(tenant_id, current_user, db)
    branch_ids = list(branch_map.keys())

    query = (
        select(Student)
        .join(ParentStudentLink, Student.id == ParentStudentLink.student_id)
        .where(
            ParentStudentLink.parent_id == current_user.id,
            ParentStudentLink.school_id.in_(branch_ids),
        )
    )
    result = await db.execute(query)
    students = result.scalars().all()

    response = []
    for s in students:
        branch = branch_map.get(s.school_id)
        response.append(
            WardSummaryResponse(
                id=s.id,
                branch_id=s.school_id,
                branch_name=branch.branch_name if branch else None,
                branch_location=branch.formatted_location if branch else None,
                admission_number=s.admission_number,
                first_name=s.first_name,
                last_name=s.last_name,
                full_name=s.full_name,
                class_arm_name=s.class_arm.name if s.class_arm else "Unassigned",
                photo_url=s.photo_url,
                attendance_percentage=98.5,
                terminal_average=79.4,
                outstanding_fee_balance=0.0
            )
        )
    return response


# --- 2. Claim / Add Ward by Admission Number (Across Any Branch in the School Group) ---
@router.post("/wards/claim", response_model=WardSummaryResponse, status_code=status.HTTP_201_CREATED)
async def claim_ward(
    payload: AddWardClaimRequest,
    tenant_id: uuid.UUID = Depends(require_tenant_id),
    current_user: User = Depends(require_roles([UserRole.PARENT])),
    db: AsyncSession = Depends(get_db)
):
    branch_map = await _resolve_group_branches(tenant_id, current_user, db)
    branch_ids = list(branch_map.keys())
    adm_num = payload.admission_number.strip().upper()

    query = select(Student).where(
        Student.school_id.in_(branch_ids),
        Student.admission_number == adm_num,
    )
    res = await db.execute(query)
    student = res.scalars().first()

    if not student:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No student found with admission number '{adm_num}' in this school group."
        )

    link_query = select(ParentStudentLink).where(
        ParentStudentLink.parent_id == current_user.id,
        ParentStudentLink.student_id == student.id
    )
    link_res = await db.execute(link_query)
    if link_res.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This student is already linked to your parent account."
        )

    # Link Parent to Student using the student's actual campus school_id
    new_link = ParentStudentLink(
        school_id=student.school_id,
        parent_id=current_user.id,
        student_id=student.id,
        relationship_type=payload.relationship_type.upper()
    )
    db.add(new_link)

    if not student.parent_email:
        student.parent_email = current_user.email

    await db.commit()
    await db.refresh(student)

    branch = branch_map.get(student.school_id)
    return WardSummaryResponse(
        id=student.id,
        branch_id=student.school_id,
        branch_name=branch.branch_name if branch else None,
        branch_location=branch.formatted_location if branch else None,
        admission_number=student.admission_number,
        first_name=student.first_name,
        last_name=student.last_name,
        full_name=student.full_name,
        class_arm_name=student.class_arm.name if student.class_arm else "Unassigned",
        photo_url=student.photo_url,
        attendance_percentage=100.0,
        terminal_average=None,
        outstanding_fee_balance=0.0
    )


# --- 3. Dual-Layer Segregated Receipt Ledger Across Branches ---
@router.get("/receipts", response_model=List[ParentReceiptLedgerItem])
async def get_parent_receipt_history(
    student_id: Optional[uuid.UUID] = None,
    tenant_id: uuid.UUID = Depends(require_tenant_id),
    current_user: User = Depends(require_roles([UserRole.PARENT])),
    db: AsyncSession = Depends(get_db)
):
    branch_map = await _resolve_group_branches(tenant_id, current_user, db)
    branch_ids = list(branch_map.keys())

    query = (
        select(PaymentReceipt, Student.first_name, Student.last_name, PaymentTransaction.reference)
        .join(PaymentTransaction, PaymentReceipt.transaction_id == PaymentTransaction.id)
        .outerjoin(Student, PaymentReceipt.student_id == Student.id)
        .where(
            PaymentReceipt.school_id.in_(branch_ids),
            PaymentTransaction.payer_user_id == current_user.id
        )
    )

    if student_id:
        query = query.where(PaymentReceipt.student_id == student_id)

    query = query.order_by(PaymentReceipt.issued_at.desc())
    res = await db.execute(query)
    rows = res.all()

    response = []
    for receipt, f_name, l_name, ref in rows:
        student_label = f"{f_name} {l_name}" if f_name and l_name else "Family Batch Payment"
        branch = branch_map.get(receipt.school_id)
        response.append(
            ParentReceiptLedgerItem(
                id=receipt.id,
                receipt_number=receipt.receipt_number,
                batch_reference=receipt.batch_reference,
                branch_id=receipt.school_id,
                branch_name=branch.branch_name if branch else None,
                branch_location=branch.formatted_location if branch else None,
                student_id=receipt.student_id,
                student_name=student_label,
                amount_paid=receipt.amount_paid,
                items_summary=receipt.items_summary,
                issued_at=receipt.issued_at,
                pdf_download_url=f"/api/v1/payments/receipts/{ref}/pdf"
            )
        )
    return response