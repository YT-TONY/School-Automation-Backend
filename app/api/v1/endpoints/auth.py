# app/api/v1/endpoints/auth.py

import uuid
from typing import Optional
from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import case, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.database import get_db
from app.core.security import (
    create_access_token,
    get_current_user,
    get_password_hash,
    verify_password,
)
from app.core.tenant import get_current_tenant
from app.models.school import School
from app.models.user import User, UserRole, GROUP_SCOPED_ROLES
from app.schemas.auth import (
    ChangePasswordRequest,
    ChangePasswordResponse,
    TokenResponse,
    UserResponse,
)


import re
from app.models.parent import ParentStudentLink
from app.models.student import Student
from app.schemas.auth import (
    ActivateByTokenRequest,
    ActivationResponse,
    ChangePasswordRequest,
    ChangePasswordResponse,
    PtaActivateRequest,
    TokenResponse,
    UserResponse,
)

router = APIRouter()


@router.post("/login", response_model=TokenResponse)
async def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    x_tenant_id: Optional[uuid.UUID] = Header(None, alias="X-Tenant-ID"),
    tenant_id: Optional[uuid.UUID] = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    normalized_email = form_data.username.strip().lower()
    active_tenant = x_tenant_id or tenant_id

    if active_tenant:
        school_res = await db.execute(
            select(School.id, School.school_group_id).where(School.id == active_tenant)
        )
        school_row = school_res.first()
        active_group_id = school_row.school_group_id if school_row else None

        tenant_filters = [User.role == UserRole.SUPER_ADMIN]
        if school_row is not None:
            # Exact campus account (staff, student, campus admin)
            tenant_filters.append(User.school_id == active_tenant)
            # Group-scoped account belonging to this campus's school group
            if active_group_id is not None:
                tenant_filters.append(
                    (User.school_id.is_(None)) & (User.school_group_id == active_group_id)
                )

        # Deterministic precedence: exact branch match, then group account, then SUPER_ADMIN
        priority = case(
            (User.school_id == active_tenant, 0),
            (
                (User.school_id.is_(None)) & (User.school_group_id == active_group_id),
                1,
            )
            if active_group_id is not None
            else (User.role == UserRole.SUPER_ADMIN, 2),
            else_=2,
        )

        query = (
            select(User)
            .where(func.lower(User.email) == normalized_email, or_(*tenant_filters))
            .order_by(priority)
        )
        user = (await db.execute(query)).scalars().first()
    else:
        # No tenant header/host (e.g. central admin or Swagger /docs testing)
        matches = (
            await db.execute(
                select(User)
                .where(func.lower(User.email) == normalized_email)
                .limit(2)
            )
        ).scalars().all()
        if len(matches) > 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Multiple accounts use this email. "
                    "Please sign in through your school portal URL (or pass X-Tenant-ID)."
                ),
            )
        user = matches[0] if matches else None

    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Inactive user account.",
        )

    # Final safety guard on branch/group membership when active_tenant is supplied
    if user.role != UserRole.SUPER_ADMIN and active_tenant:
        if user.role in GROUP_SCOPED_ROLES:
            if not user.school_group_id:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Account is not linked to a school group.",
                )
            branch_res = await db.execute(
                select(School.id).where(
                    School.id == active_tenant,
                    School.school_group_id == user.school_group_id,
                )
            )
            if not branch_res.scalars().first():
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="User does not belong to the requested school group.",
                )
        elif user.school_id != active_tenant:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User does not belong to the requested school portal.",
            )

    role_str = user.role.value if hasattr(user.role, "value") else str(user.role)
    school_id_str = str(user.school_id) if user.school_id else None
    group_id_str = str(user.school_group_id) if user.school_group_id else None

    access_token = create_access_token(
        data={
            "sub": str(user.id),
            "school_group_id": group_id_str,
            "school_id": school_id_str,
            "role": role_str,
        }
    )

    return TokenResponse(
        access_token=access_token,
        token_type="bearer",
        user_id=user.id,
        email=user.email,
        role=role_str,
        school_group_id=user.school_group_id,
        school_id=user.school_id,
        must_change_password=user.must_change_password,
    )


@router.get("/me", response_model=UserResponse)
async def get_my_profile(current_user: User = Depends(get_current_user)):
    return current_user


@router.post("/change-password", response_model=ChangePasswordResponse)
async def change_password(
    payload: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not verify_password(payload.current_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect.",
        )

    if payload.new_password == payload.current_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be different from your current password.",
        )

    current_user.hashed_password = get_password_hash(payload.new_password)
    current_user.must_change_password = False
    await db.commit()

    return ChangePasswordResponse(
        message="Password updated successfully.",
        must_change_password=False,
    )
    
def _nigerian_phone_candidates(raw_phone: str) -> Optional[set[str]]:
    digits = re.sub(r"\D", "", raw_phone or "")
    if not digits:
        return None
    if digits.startswith("2340") and len(digits) == 14:
        national = digits[4:]
    elif digits.startswith("234") and len(digits) == 13:
        national = digits[3:]
    elif digits.startswith("0") and len(digits) == 11:
        national = digits[1:]
    elif len(digits) == 10:
        national = digits
    elif 10 <= len(digits) <= 13:
        return {digits}
    else:
        return None
    return {f"234{national}", f"0{national}", national, f"2340{national}"}


@router.post("/activate/pta", response_model=ActivationResponse)
async def activate_account_via_pta(
    payload: PtaActivateRequest,
    x_tenant_id: Optional[uuid.UUID] = Header(None, alias="X-Tenant-ID"),
    tenant_id: Optional[uuid.UUID] = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    active_tenant = x_tenant_id or tenant_id
    if not active_tenant:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please open this activation link from your school's portal (or pass X-Tenant-ID).",
        )

    phone_candidates = _nigerian_phone_candidates(payload.phone_number)
    if not phone_candidates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter a valid phone number.",
        )

    normalized_admission = payload.admission_number.strip().lower()

    rows = (
        await db.execute(
            select(User, Student)
            .join(ParentStudentLink, ParentStudentLink.parent_id == User.id)
            .join(Student, Student.id == ParentStudentLink.student_id)
            .where(
                ParentStudentLink.school_id == active_tenant,
                Student.school_id == active_tenant,
                func.lower(func.btrim(Student.admission_number)) == normalized_admission,
                User.role == UserRole.PARENT,
            )
            .with_for_update(of=User)
        )
    ).all()

    matched_users: dict[uuid.UUID, User] = {}
    for parent_user, student in rows:
        stored_raw = parent_user.phone_number or student.parent_phone
        if not stored_raw:
            continue
        if re.sub(r"\D", "", stored_raw) in phone_candidates:
            matched_users[parent_user.id] = parent_user

    if not matched_users:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="We could not match that phone number and admission number for this school.",
        )
    if len(matched_users) > 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Multiple accounts matched. Please contact the school office to complete activation.",
        )

    user = next(iter(matched_users.values()))
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Account is inactive. Please contact the school office.",
        )
    if not user.must_change_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This account has already been activated. Please sign in or contact the school office.",
        )
    if verify_password(payload.new_password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Choose a new password that is different from your temporary password.",
        )

    user.hashed_password = get_password_hash(payload.new_password)
    user.must_change_password = False
    await db.commit()

    return ActivationResponse(
        message="Account activated successfully. You can now sign in.",
        email=user.email,
        must_change_password=False,
    )