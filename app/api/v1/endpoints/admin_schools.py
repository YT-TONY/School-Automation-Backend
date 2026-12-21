# app/api/v1/endpoints/admin_schools.py

import copy
import uuid
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.core.security import get_password_hash, require_roles
from app.models.school import School, SchoolGroup, TIER_BRANCH_QUOTAS
from app.models.user import User, UserRole
from app.schemas.admin_school import (
    AdminSchoolConfigUpdateRequest,
    AdminSchoolListItem,
    SchoolOnboardCreate,
    SchoolOnboardResponse,
)
from app.schemas.school import (
    DEFAULT_WHITE_LABEL_BRANDING,
    DEFAULT_WHITE_LABEL_SETTINGS,
    SchoolConfigResponse,
    WhiteLabelBrandingPayload,
    apply_jsonb_patch,
    merge_white_label_dicts,
    validate_settings_patch,
)

router = APIRouter()

SUPER_ADMIN_ROLE = [UserRole.SUPER_ADMIN]


@router.get("", response_model=List[AdminSchoolListItem])
@router.get("/", response_model=List[AdminSchoolListItem], include_in_schema=False)
async def list_school_tenants(
    tier: Optional[int] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    search: Optional[str] = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    """Super Admin directory listing all school campuses/tenants with merged branding & settings."""
    query = select(School).options(selectinload(School.school_group))

    if tier is not None:
        query = query.where(School.tier == tier)
    if is_active is not None:
        query = query.where(School.is_active == is_active)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                School.name.ilike(term),
                School.branch_name.ilike(term),
                School.slug.ilike(term),
                School.subdomain.ilike(term),
                School.custom_domain.ilike(term),
            )
        )

    query = query.order_by(School.created_at.desc()).offset(skip).limit(limit)
    res = await db.execute(query)
    schools = res.scalars().all()

    items: List[AdminSchoolListItem] = []
    for school in schools:
        group = school.school_group
        resolved_branding = merge_white_label_dicts(
            DEFAULT_WHITE_LABEL_BRANDING,
            group.branding if group else None,
            school.branding,
        )
        resolved_settings = merge_white_label_dicts(
            DEFAULT_WHITE_LABEL_SETTINGS,
            group.settings if group else None,
            school.settings,
        )
        items.append(
            AdminSchoolListItem(
                id=school.id,
                school_group_id=school.school_group_id,
                name=school.name,
                branch_name=school.branch_name,
                branch_code=school.branch_code,
                is_head_office=school.is_head_office,
                slug=school.slug,
                subdomain=school.subdomain,
                custom_domain=school.custom_domain or (group.custom_domain if group else None),
                tier=school.tier,
                max_branches=group.max_branches if group else 1,
                is_active=school.is_active,
                status="ACTIVE" if school.is_active else "INACTIVE",
                has_intro_website=bool(resolved_settings.get("has_intro_website", False)),
                formatted_location=school.formatted_location,
                branding=resolved_branding,
                settings=resolved_settings,
                created_at=school.created_at,
                updated_at=school.updated_at,
            )
        )
    return items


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

    clean_slug = payload.slug.strip().lower()
    clean_subdomain = payload.subdomain.strip().lower() if payload.subdomain else None
    clean_domain = payload.custom_domain.strip().lower() if payload.custom_domain else None

    school_collision_q = select(School.id).where(
        or_(
            School.slug == clean_slug,
            School.subdomain == clean_subdomain if clean_subdomain else False,
            School.custom_domain == clean_domain if clean_domain else False,
        )
    )
    if (await db.execute(school_collision_q)).scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A school with this slug, subdomain, or custom domain already exists.",
        )

    group_collision_q = select(SchoolGroup.id).where(
        or_(
            SchoolGroup.slug == clean_slug,
            SchoolGroup.custom_domain == clean_domain if clean_domain else False,
        )
    )
    if (await db.execute(group_collision_q)).scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A school group with this slug or custom domain already exists.",
        )

    resolved_quota = (
        payload.max_branches
        if payload.max_branches is not None
        else TIER_BRANCH_QUOTAS[payload.tier]
    )

    if payload.branding:
        validated_branding = WhiteLabelBrandingPayload(**payload.branding).model_dump(exclude_unset=True)
        default_branding = apply_jsonb_patch(DEFAULT_WHITE_LABEL_BRANDING, validated_branding)
    else:
        default_branding = copy.deepcopy(DEFAULT_WHITE_LABEL_BRANDING)

    base_settings = copy.deepcopy(DEFAULT_WHITE_LABEL_SETTINGS)
    base_settings["enable_whatsapp_bot"] = payload.tier >= 2
    base_settings["allow_branch_whatsapp_override"] = payload.tier >= 4
    base_settings["has_intro_website"] = payload.has_intro_website
    default_settings = (
        apply_jsonb_patch(base_settings, validate_settings_patch(payload.settings))
        if payload.settings
        else base_settings
    )

    # 1. Create parent SchoolGroup (Tenant)
    new_group = SchoolGroup(
        name=payload.name,
        slug=clean_slug,
        custom_domain=clean_domain,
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
        slug=clean_slug,
        subdomain=clean_subdomain,
        custom_domain=clean_domain,
        tier=payload.tier,
        branding=copy.deepcopy(default_branding),
        settings=copy.deepcopy(default_settings),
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


# --- Super Admin Dynamic Branding / CMS / Admissions Config ---
@router.patch("/{school_id}/config", response_model=SchoolConfigResponse, status_code=status.HTTP_200_OK)
async def update_school_config_as_super_admin(
    school_id: uuid.UUID,
    payload: AdminSchoolConfigUpdateRequest,
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    """Deep-merges dynamic UI presets (surfaceStyle, glassTintStrength, loginHeroMode, etc.), intro_site_config, and admissions_config."""
    res = await db.execute(
        select(School)
        .options(selectinload(School.school_group))
        .where(School.id == school_id)
    )
    school = res.scalars().first()
    if not school:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="School tenant not found.")

    branding_patch = payload.branding.model_dump(exclude_unset=True) if payload.branding else {}
    settings_patch = validate_settings_patch(payload.settings) if payload.settings else {}

    if payload.intro_site_config is not None:
        settings_patch = apply_jsonb_patch(
            settings_patch,
            {"intro_site_config": payload.intro_site_config.model_dump(exclude_unset=True)},
        )
    if payload.admissions_config is not None:
        settings_patch = apply_jsonb_patch(
            settings_patch,
            {"admissions_config": payload.admissions_config.model_dump(exclude_unset=True)},
        )
    if payload.has_intro_website is not None:
        settings_patch["has_intro_website"] = payload.has_intro_website

    if payload.custom_domain is not None:
        new_domain = payload.custom_domain.strip().lower() or None
        if new_domain:
            dup_res = await db.execute(
                select(School.id).where(School.custom_domain == new_domain, School.id != school.id)
            )
            if dup_res.scalars().first():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Custom domain '{new_domain}' is already assigned to another campus.",
                )
        school.custom_domain = new_domain

    if payload.school_type is not None:
        school.school_type = payload.school_type

    if payload.is_active is not None:
        school.is_active = payload.is_active

    if branding_patch:
        school.branding = apply_jsonb_patch(school.branding, branding_patch)

    if settings_patch:
        school.settings = apply_jsonb_patch(school.settings, settings_patch)

    if payload.apply_to_all_branches and school.school_group:
        group = school.school_group
        if branding_patch:
            group.branding = apply_jsonb_patch(group.branding, branding_patch)
        if settings_patch:
            group.settings = apply_jsonb_patch(group.settings, settings_patch)

        siblings_res = await db.execute(select(School).where(School.school_group_id == group.id))
        for branch in siblings_res.scalars().all():
            if branding_patch:
                branch.branding = apply_jsonb_patch(branch.branding, branding_patch)
            if settings_patch:
                branch.settings = apply_jsonb_patch(branch.settings, settings_patch)

    await db.commit()

    refreshed = await db.execute(
        select(School)
        .options(selectinload(School.school_group))
        .where(School.id == school.id)
    )
    return SchoolConfigResponse.model_validate(refreshed.scalars().first())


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