# app/core/tenant.py

import uuid
from contextvars import ContextVar
from typing import Optional, Callable
from fastapi import Depends, HTTPException, status, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.models.school import School, SchoolGroup
from app.models.user import User, UserRole, GROUP_SCOPED_ROLES

_tenant_school_id: ContextVar[Optional[uuid.UUID]] = ContextVar("tenant_school_id", default=None)
_tenant_group_id: ContextVar[Optional[uuid.UUID]] = ContextVar("tenant_group_id", default=None)
_tenant_subdomain: ContextVar[Optional[str]] = ContextVar("tenant_subdomain", default=None)
_tenant_domain: ContextVar[Optional[str]] = ContextVar("tenant_domain", default=None)


def set_current_tenant(
    school_id: Optional[uuid.UUID] = None,
    subdomain: Optional[str] = None,
    domain: Optional[str] = None,
    group_id: Optional[uuid.UUID] = None,
) -> None:
    _tenant_school_id.set(school_id)
    _tenant_group_id.set(group_id)
    _tenant_subdomain.set(subdomain)
    _tenant_domain.set(domain)


def get_current_tenant() -> Optional[uuid.UUID]:
    return _tenant_school_id.get()


def get_current_group_tenant() -> Optional[uuid.UUID]:
    return _tenant_group_id.get()


def get_current_subdomain() -> Optional[str]:
    return _tenant_subdomain.get()


def get_current_domain() -> Optional[str]:
    return _tenant_domain.get()


def require_tenant_id() -> uuid.UUID:
    tenant_id = get_current_tenant()
    if not tenant_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Branch context missing. Provide a valid X-Tenant-ID header or access via a recognized campus domain.",
        )
    return tenant_id


async def get_current_school(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> School:
    tenant_id = get_current_tenant()
    subdomain = get_current_subdomain()
    domain = get_current_domain()

    query = select(School).options(selectinload(School.school_group))
    if tenant_id:
        query = query.where(School.id == tenant_id)
    elif subdomain or domain:
        query = query.where(
            (School.subdomain == subdomain)
            | (School.custom_domain == domain)
            | (School.slug == subdomain)
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Branch context missing.",
        )

    result = await db.execute(query)
    school = result.scalars().first()

    if not school:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Campus portal not found for this domain or tenant ID.",
        )
    if not school.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This campus portal account is currently inactive.",
        )
    if school.school_group and not school.school_group.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This school group account is currently inactive.",
        )
    return school


def verify_user_branch_access(user: User, school: School) -> None:
    """Enforces strict branch lock for campus staff while allowing group-wide roles across their group's branches."""
    if user.role == UserRole.SUPER_ADMIN:
        return

    if user.role in GROUP_SCOPED_ROLES:
        if not user.school_group_id or user.school_group_id != school.school_group_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: This branch belongs to a different school group.",
            )
        return

    # Branch-bound staff (BRANCH_ADMIN, PRINCIPAL, SCHOOL_ADMIN, VP, BURSAR, TEACHER, etc.)
    if not user.school_id or user.school_id != school.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: Your staff permissions are restricted to your assigned campus.",
        )


def require_tier(min_tier: int) -> Callable:
    """Dependency factory enforcing subscription tier requirements (e.g. Tier 2+ routes)."""
    async def tier_dependency(school: School = Depends(get_current_school)) -> School:
        effective_tier = max(school.tier, school.school_group.tier if school.school_group else 1)
        if effective_tier < min_tier:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"This feature requires a Tier {min_tier} subscription. Your school is currently on Tier {effective_tier}.",
            )
        return school

    return tier_dependency