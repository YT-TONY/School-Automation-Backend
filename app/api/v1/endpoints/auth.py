# app/api/v1/endpoints/auth.py

import uuid
from typing import Optional
from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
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

router = APIRouter()


@router.post("/login", response_model=TokenResponse)
async def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    x_tenant_id: Optional[uuid.UUID] = Header(None, alias="X-Tenant-ID"),
    tenant_id: Optional[uuid.UUID] = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    query = select(User).where(User.email == form_data.username)
    result = await db.execute(query)
    user = result.scalars().first()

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

    # Validate branch/group access if X-Tenant-ID (active campus) is supplied
    active_tenant = x_tenant_id or tenant_id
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