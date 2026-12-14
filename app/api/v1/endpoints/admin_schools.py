# app/api/v1/endpoints/admin_schools.py

import uuid
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.database import get_db
from app.core.security import get_password_hash, require_roles
from app.models.school import School, SchoolGroup, TIER_BRANCH_QUOTAS
from app.models.user import User, UserRole
from app.schemas.admin_school import SchoolOnboardCreate, SchoolOnboardResponse

router = APIRouter()

SUPER_ADMIN_ROLE = [UserRole.SUPER_ADMIN]


@router.post("", response_model=SchoolOnboardResponse, status_code=status.HTTP_201_CREATED)
@router.post("/", response_model=SchoolOnboardResponse, status_code=status.HTTP_201_CREATED, include_in_schema=False)
async def register_new_school_tenant(
    payload: SchoolOnboardCreate,
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    if payload.tier not in TIER_BRANCH_QUOTAS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid tier level. Must be 1 (T1 Single), 2 (T2 Single), 3 (T2 Multi), 4 (Enterprise), or 5 (Large Group).",
        )

    slug_q = select(School).where(
        (School.slug == payload.slug.lower())
        | (School.subdomain == payload.subdomain.lower() if payload.subdomain else False)
        | (School.custom_domain == payload.custom_domain.lower() if payload.custom_domain else False)
    )
    res = await db.execute(slug_q)
    if res.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A school with this slug, subdomain, or custom domain already exists.",
        )

    resolved_quota = (
        payload.max_branches
        if payload.max_branches is not None
        else TIER_BRANCH_QUOTAS[payload.tier]
    )

    default_branding = payload.branding or {
        "primary_color": "#1E3A8A",
        "secondary_color": "#F59E0B",
        "background_color": "#F8FAFC",
    }
    default_settings = payload.settings or {
        "enable_whatsapp_bot": payload.tier >= 2,
        "allow_branch_whatsapp_override": payload.tier >= 4,
        "allow_parent_pin_purchase": True,
        "pass_mark_threshold": 50,
        "minimum_payment_percentage": 50,
        "result_release_fee_threshold": 100,
        "current_session": "2025/2026",
        "current_term": "First Term",
    }

    # 1. Create parent SchoolGroup (Tenant)
    new_group = SchoolGroup(
        name=payload.name,
        slug=payload.slug.lower(),
        custom_domain=payload.custom_domain.lower() if payload.custom_domain else None,
        head_office_address=payload.head_office_address,
        city=payload.city,
        state=payload.state,
        country=payload.country,
        contact_email=payload.admin_email,
        support_phone=payload.branch_phone or payload.admin_phone,
        tier=payload.tier,
        max_branches=resolved_quota,
        settlement_mode=payload.settlement_mode,
        branding=default_branding,
        settings=default_settings,
    )
    db.add(new_group)
    await db.flush()

    # 2. Create primary Head Office Branch (School)
    new_school = School(
        school_group_id=new_group.id,
        name=payload.name,
        branch_name=payload.branch_name,
        branch_code=payload.branch_code.upper(),
        is_head_office=True,
        branch_address=payload.head_office_address,
        city=payload.city,
        state=payload.state,
        branch_phone=payload.branch_phone or payload.admin_phone,
        branch_email=payload.admin_email,
        slug=payload.slug.lower(),
        subdomain=payload.subdomain.lower() if payload.subdomain else None,
        custom_domain=payload.custom_domain.lower() if payload.custom_domain else None,
        tier=payload.tier,
        branding=default_branding,
        settings=default_settings,
    )
    db.add(new_school)
    await db.flush()

    # 3. Provision Primary Admin (TENANT_ADMIN for Multi-Branch packages; SCHOOL_ADMIN for single-campus)
    is_multi_branch = payload.tier >= 3 or (resolved_quota is None or resolved_quota > 1)
    admin_role = UserRole.TENANT_ADMIN if is_multi_branch else UserRole.SCHOOL_ADMIN

    admin_user = User(
        school_group_id=new_group.id,
        school_id=None if is_multi_branch else new_school.id,
        email=payload.admin_email,
        hashed_password=get_password_hash(payload.admin_password),
        full_name=payload.admin_full_name,
        phone_number=payload.admin_phone,
        staff_title=payload.admin_title or ("Group Proprietor / Tenant Admin" if is_multi_branch else "School Administrator"),
        role=admin_role,
        is_active=True,
    )
    db.add(admin_user)

    await db.commit()
    await db.refresh(new_group)
    await db.refresh(new_school)
    await db.refresh(admin_user)

    return SchoolOnboardResponse(
        school_group_id=new_group.id,
        school_id=new_school.id,
        school_name=new_school.name,
        branch_name=new_school.branch_name,
        branch_code=new_school.branch_code,
        formatted_location=new_school.formatted_location,
        tier=new_group.tier,
        max_branches=new_group.max_branches,
        slug=new_school.slug,
        subdomain=new_school.subdomain,
        custom_domain=new_school.custom_domain,
        admin_user_id=admin_user.id,
        admin_role=admin_user.role.value,
        admin_email=admin_user.email,
        created_at=new_school.created_at,
    )


# --- Super Admin Tenant Tier & Branch Quota Management ---
@router.patch("/{school_id}/tier", status_code=status.HTTP_200_OK)
async def update_school_tier(
    school_id: uuid.UUID,
    tier: int,
    max_branches: Optional[int] = None,
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    if tier not in TIER_BRANCH_QUOTAS:
        raise HTTPException(
            status_code=400,
            detail="Invalid tier level. Must be 1, 2, 3 (Multi-Branch), 4 (Enterprise), or 5 (Large Group).",
        )

    query = select(School).where(School.id == school_id)
    res = await db.execute(query)
    school = res.scalars().first()

    if not school:
        raise HTTPException(status_code=404, detail="School tenant not found.")

    school.tier = tier
    resolved_quota = max_branches if max_branches is not None else TIER_BRANCH_QUOTAS[tier]

    if school.school_group_id:
        grp_res = await db.execute(select(SchoolGroup).where(SchoolGroup.id == school.school_group_id))
        group = grp_res.scalars().first()
        if group:
            group.tier = tier
            group.max_branches = resolved_quota
            # Sync tier across all sibling branches in the group
            siblings_res = await db.execute(select(School).where(School.school_group_id == group.id))
            for branch in siblings_res.scalars().all():
                branch.tier = tier

    await db.commit()
    return {
        "school_id": str(school.id),
        "school_group_id": str(school.school_group_id) if school.school_group_id else None,
        "school_name": school.name,
        "updated_tier": school.tier,
        "max_branches": resolved_quota,
    }