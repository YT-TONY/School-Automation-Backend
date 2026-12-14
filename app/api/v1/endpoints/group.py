# app/api/v1/endpoints/group.py

import uuid
from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.core.security import get_password_hash, require_roles
from app.models.academic import ClassArm
from app.models.invoice import Invoice
from app.models.school import School, SchoolGroup
from app.models.student import Student
from app.models.user import User, UserRole, BRANCH_LEADERSHIP_ROLES
from app.schemas.group import (
    AppointPrincipalRequest,
    BranchCreateRequest,
    BranchPrincipalSummary,
    BranchSummaryResponse,
    BranchUpdateRequest,
    GroupOverviewResponse,
    StudentTransferRequest,
)

router = APIRouter()

TENANT_LEADERS = [UserRole.TENANT_ADMIN, UserRole.SUPER_ADMIN]
GROUP_VIEWERS = [UserRole.TENANT_ADMIN, UserRole.GROUP_BURSAR, UserRole.SUPER_ADMIN]


def _require_user_group_id(current_user: User) -> uuid.UUID:
    if not current_user.school_group_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not attached to a multi-branch school group.",
        )
    return current_user.school_group_id


async def _build_branch_summary(branch: School, db: AsyncSession) -> BranchSummaryResponse:
    st_count = (
        await db.execute(select(func.count(Student.id)).where(Student.school_id == branch.id))
    ).scalar() or 0
    staff_count = (
        await db.execute(select(func.count(User.id)).where(User.school_id == branch.id, User.role != UserRole.STUDENT))
    ).scalar() or 0
    collected = (
        await db.execute(select(func.coalesce(func.sum(Invoice.amount_paid), 0.0)).where(Invoice.school_id == branch.id))
    ).scalar() or 0.0

    principals_res = await db.execute(
        select(User).where(User.school_id == branch.id, User.role.in_(BRANCH_LEADERSHIP_ROLES))
    )
    principals = [BranchPrincipalSummary.model_validate(p) for p in principals_res.scalars().all()]

    wa_cfg = branch.resolve_whatsapp_config()

    return BranchSummaryResponse(
        id=branch.id,
        school_group_id=branch.school_group_id,
        name=branch.name,
        branch_name=branch.branch_name,
        branch_code=branch.branch_code,
        is_head_office=branch.is_head_office,
        branch_address=branch.branch_address,
        city=branch.city,
        state=branch.state,
        formatted_location=branch.formatted_location,
        branch_phone=branch.branch_phone,
        branch_email=branch.branch_email,
        slug=branch.slug,
        subdomain=branch.subdomain,
        school_type=branch.school_type,
        is_active=branch.is_active,
        has_paystack_subaccount=bool(branch.paystack_subaccount_code),
        whatsapp_status=wa_cfg["source"],
        whatsapp_display_number=wa_cfg["display_number"],
        student_count=int(st_count),
        staff_count=int(staff_count),
        total_revenue_collected=float(collected),
        principals=principals,
        created_at=branch.created_at,
    )


# --- 1. Consolidated Group Overview Dashboard ---
@router.get("/overview", response_model=GroupOverviewResponse)
async def get_group_overview(
    current_user: User = Depends(require_roles(GROUP_VIEWERS)),
    db: AsyncSession = Depends(get_db),
):
    group_id = _require_user_group_id(current_user)
    grp_res = await db.execute(
        select(SchoolGroup).options(selectinload(SchoolGroup.branches)).where(SchoolGroup.id == group_id)
    )
    group = grp_res.scalars().first()
    if not group:
        raise HTTPException(status_code=404, detail="School group not found.")

    branch_summaries = [await _build_branch_summary(b, db) for b in group.branches]
    branch_ids = [b.id for b in group.branches]

    total_billed = 0.0
    total_collected = 0.0
    if branch_ids:
        fin_res = await db.execute(
            select(
                func.coalesce(func.sum(Invoice.total_amount), 0.0),
                func.coalesce(func.sum(Invoice.amount_paid), 0.0),
            ).where(Invoice.school_id.in_(branch_ids))
        )
        billed_val, paid_val = fin_res.one()
        total_billed = float(billed_val)
        total_collected = float(paid_val)

    return GroupOverviewResponse(
        group_id=group.id,
        group_name=group.name,
        slug=group.slug,
        head_office_address=group.head_office_address,
        city=group.city,
        state=group.state,
        formatted_hq_location=group.formatted_hq_location,
        tier=group.tier,
        max_branches=group.max_branches,
        branches_used=len(group.branches),
        settlement_mode=group.settlement_mode,
        total_students=sum(b.student_count for b in branch_summaries),
        total_staff=sum(b.staff_count for b in branch_summaries),
        total_billed=total_billed,
        total_collected=total_collected,
        total_outstanding=max(0.0, total_billed - total_collected),
        branches=branch_summaries,
    )


# --- 2. List All Branches in Group ---
@router.get("/branches", response_model=List[BranchSummaryResponse])
async def list_group_branches(
    current_user: User = Depends(require_roles(GROUP_VIEWERS)),
    db: AsyncSession = Depends(get_db),
):
    group_id = _require_user_group_id(current_user)
    res = await db.execute(
        select(School)
        .options(selectinload(School.school_group))
        .where(School.school_group_id == group_id)
        .order_by(School.is_head_office.desc(), School.created_at.asc())
    )
    branches = res.scalars().all()
    return [await _build_branch_summary(b, db) for b in branches]


# --- 3. Create New Campus / Branch (Enforces Package Branch Quota) ---
@router.post("/branches", response_model=BranchSummaryResponse, status_code=status.HTTP_201_CREATED)
async def create_group_branch(
    payload: BranchCreateRequest,
    current_user: User = Depends(require_roles(TENANT_LEADERS)),
    db: AsyncSession = Depends(get_db),
):
    group_id = _require_user_group_id(current_user)
    grp_res = await db.execute(
        select(SchoolGroup).options(selectinload(SchoolGroup.branches)).where(SchoolGroup.id == group_id)
    )
    group = grp_res.scalars().first()
    if not group:
        raise HTTPException(status_code=404, detail="School group not found.")

    if group.max_branches is not None and len(group.branches) >= group.max_branches:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Branch quota reached ({len(group.branches)}/{group.max_branches} campuses). "
                "Upgrade your Nexoraa subscription tier to add more campuses."
            ),
        )

    dup_check = await db.execute(
        select(School).where(
            (School.slug == payload.slug.lower())
            | (School.subdomain == payload.subdomain.lower() if payload.subdomain else False)
        )
    )
    if dup_check.scalars().first():
        raise HTTPException(status_code=400, detail="A branch with this slug or subdomain already exists.")

    new_branch = School(
        school_group_id=group.id,
        name=group.name,
        branch_name=payload.branch_name,
        branch_code=payload.branch_code.upper(),
        is_head_office=False,
        branch_address=payload.branch_address,
        city=payload.city,
        state=payload.state,
        branch_phone=payload.branch_phone,
        branch_email=payload.branch_email,
        slug=payload.slug.lower(),
        subdomain=payload.subdomain.lower() if payload.subdomain else None,
        paystack_subaccount_code=payload.paystack_subaccount_code,
        school_type=payload.school_type,
        tier=group.tier,
        branding=dict(group.branding or {}),
        settings=dict(group.settings or {}),
    )
    db.add(new_branch)
    await db.flush()

    if payload.principal_email and payload.principal_password and payload.principal_full_name:
        if payload.principal_role not in BRANCH_LEADERSHIP_ROLES:
            raise HTTPException(status_code=400, detail="Principal role must be PRINCIPAL or BRANCH_ADMIN.")
        principal_user = User(
            school_group_id=group.id,
            school_id=new_branch.id,
            email=payload.principal_email,
            hashed_password=get_password_hash(payload.principal_password),
            full_name=payload.principal_full_name,
            phone_number=payload.principal_phone,
            staff_title=payload.principal_title,
            role=payload.principal_role,
            is_active=True,
        )
        db.add(principal_user)

    await db.commit()
    await db.refresh(new_branch)
    new_branch.school_group = group
    return await _build_branch_summary(new_branch, db)


# --- 4. Update Branch Location, Contacts & WhatsApp Override ---
@router.patch("/branches/{branch_id}", response_model=BranchSummaryResponse)
async def update_group_branch(
    branch_id: uuid.UUID,
    payload: BranchUpdateRequest,
    current_user: User = Depends(require_roles(TENANT_LEADERS)),
    db: AsyncSession = Depends(get_db),
):
    group_id = _require_user_group_id(current_user)
    res = await db.execute(
        select(School)
        .options(selectinload(School.school_group))
        .where(School.id == branch_id, School.school_group_id == group_id)
    )
    branch = res.scalars().first()
    if not branch:
        raise HTTPException(status_code=404, detail="Branch not found in your school group.")

    update_data = payload.model_dump(exclude_unset=True)
    if "whatsapp_phone_number_id" in update_data and branch.school_group:
        allow_override = (branch.school_group.settings or {}).get("allow_branch_whatsapp_override", True)
        if not allow_override:
            raise HTTPException(
                status_code=403,
                detail="Branch-level WhatsApp overrides are disabled on your current package.",
            )

    for field, val in update_data.items():
        if field == "branch_code" and val:
            val = val.upper()
        setattr(branch, field, val)

    await db.commit()
    await db.refresh(branch)
    return await _build_branch_summary(branch, db)


# --- 5. Appoint Multiple Principals / Branch Admins on a Campus ---
@router.post("/branches/{branch_id}/principals", response_model=BranchPrincipalSummary, status_code=status.HTTP_201_CREATED)
async def appoint_branch_principal(
    branch_id: uuid.UUID,
    payload: AppointPrincipalRequest,
    current_user: User = Depends(require_roles(TENANT_LEADERS)),
    db: AsyncSession = Depends(get_db),
):
    group_id = _require_user_group_id(current_user)
    if payload.role not in BRANCH_LEADERSHIP_ROLES:
        raise HTTPException(status_code=400, detail="Role must be PRINCIPAL or BRANCH_ADMIN.")

    branch_res = await db.execute(
        select(School).where(School.id == branch_id, School.school_group_id == group_id)
    )
    branch = branch_res.scalars().first()
    if not branch:
        raise HTTPException(status_code=404, detail="Branch not found in your school group.")

    existing = await db.execute(
        select(User).where(User.school_id == branch.id, User.email == payload.email)
    )
    if existing.scalars().first():
        raise HTTPException(status_code=400, detail="A staff account with this email already exists on this campus.")

    principal = User(
        school_group_id=group_id,
        school_id=branch.id,
        email=payload.email,
        hashed_password=get_password_hash(payload.password),
        full_name=payload.full_name,
        phone_number=payload.phone_number,
        staff_title=payload.staff_title,
        role=payload.role,
        is_active=True,
    )
    db.add(principal)
    await db.commit()
    await db.refresh(principal)
    return BranchPrincipalSummary.model_validate(principal)


# --- 6. Inter-Branch Student Transfer ---
@router.post("/students/{student_id}/transfer", status_code=status.HTTP_200_OK)
async def transfer_student_between_branches(
    student_id: uuid.UUID,
    payload: StudentTransferRequest,
    current_user: User = Depends(require_roles(TENANT_LEADERS)),
    db: AsyncSession = Depends(get_db),
):
    group_id = _require_user_group_id(current_user)

    branches_res = await db.execute(select(School).where(School.school_group_id == group_id))
    group_branches = {b.id: b for b in branches_res.scalars().all()}

    if payload.target_branch_id not in group_branches:
        raise HTTPException(status_code=404, detail="Target campus does not belong to your school group.")

    st_res = await db.execute(
        select(Student).where(Student.id == student_id, Student.school_id.in_(list(group_branches.keys())))
    )
    student = st_res.scalars().first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found in your school group.")

    arm_res = await db.execute(
        select(ClassArm).where(
            ClassArm.id == payload.target_class_arm_id,
            ClassArm.school_id == payload.target_branch_id,
        )
    )
    target_arm = arm_res.scalars().first()
    if not target_arm:
        raise HTTPException(status_code=400, detail="Target class arm does not belong to the destination campus.")

    source_branch = group_branches[student.school_id]
    target_branch = group_branches[payload.target_branch_id]

    student.school_id = target_branch.id
    student.class_arm_id = target_arm.id
    await db.commit()

    return {
        "student_id": str(student.id),
        "admission_number": student.admission_number,
        "from_branch": source_branch.branch_name,
        "to_branch": target_branch.branch_name,
        "to_branch_location": target_branch.formatted_location,
        "assigned_class_arm": target_arm.name,
        "message": f"Transferred {student.first_name} {student.last_name} to {target_branch.full_branch_title}.",
    }