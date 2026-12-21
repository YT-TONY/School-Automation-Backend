# app/api/v1/endpoints/schools.py

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import inspect as sa_inspect, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.core.security import require_roles
from app.core.tenant import get_current_school
from app.models.school import School, SchoolGroup
from app.models.user import User, UserRole
from app.schemas.school import (
    SchoolConfigResponse,
    SchoolWhiteLabelUpdateRequest,
    apply_jsonb_patch,
    validate_settings_patch,
)

router = APIRouter()


async def _load_school_with_group(school: School, db: AsyncSession) -> School:
    """Ensures school_group is eagerly loaded so white-label branding, HQ location, and quotas resolve cleanly."""
    if school.school_group_id and "school_group" in sa_inspect(school).unloaded:
        res = await db.execute(
            select(School)
            .options(selectinload(School.school_group))
            .where(School.id == school.id)
        )
        loaded = res.scalars().first()
        if loaded:
            return loaded
    return school


@router.get("/config", response_model=SchoolConfigResponse)
async def get_school_public_config(
    current_school: School = Depends(get_current_school),
    db: AsyncSession = Depends(get_db),
):
    """Returns white-label branding, surface preset tokens, CMS/admissions configs, and campus info."""
    school = await _load_school_with_group(current_school, db)
    return SchoolConfigResponse.model_validate(school)


@router.get("/resolve", response_model=SchoolConfigResponse)
async def resolve_white_label_portal(
    host: Optional[str] = Query(default=None, description="Incoming custom domain or subdomain host"),
    slug: Optional[str] = Query(default=None, description="Campus or school group slug"),
    db: AsyncSession = Depends(get_db),
):
    """Public white-label bootstrapper: resolves tenant ID, colors, logo, and campus info from host or slug."""
    if not host and not slug:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide either 'host' or 'slug' to resolve white-label portal configuration.",
        )

    clean_host = host.split(":")[0].strip().lower() if host else None
    subdomain_candidate = clean_host.split(".")[0] if clean_host and "." in clean_host else clean_host

    conditions = []
    if slug:
        conditions.append(School.slug == slug.strip().lower())
    if clean_host:
        conditions.append(School.custom_domain == clean_host)
    if subdomain_candidate:
        conditions.append(School.subdomain == subdomain_candidate)
        conditions.append(School.slug == subdomain_candidate)

    res = await db.execute(
        select(School)
        .options(selectinload(School.school_group))
        .where(School.is_active == True, or_(*conditions))
    )
    school = res.scalars().first()

    if not school:
        group_conditions = []
        if slug:
            group_conditions.append(SchoolGroup.slug == slug.strip().lower())
        if clean_host:
            group_conditions.append(SchoolGroup.custom_domain == clean_host)
        if subdomain_candidate:
            group_conditions.append(SchoolGroup.slug == subdomain_candidate)

        grp_res = await db.execute(
            select(SchoolGroup).where(SchoolGroup.is_active == True, or_(*group_conditions))
        )
        group = grp_res.scalars().first()
        if group:
            branch_res = await db.execute(
                select(School)
                .options(selectinload(School.school_group))
                .where(School.school_group_id == group.id, School.is_active == True)
                .order_by(School.is_head_office.desc(), School.created_at.asc())
            )
            school = branch_res.scalars().first()

    if not school:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="White-label school portal not found.")

    return SchoolConfigResponse.model_validate(school)


@router.patch("/branding", response_model=SchoolConfigResponse)
async def update_school_white_label_branding(
    payload: SchoolWhiteLabelUpdateRequest,
    current_school: School = Depends(get_current_school),
    current_user: User = Depends(
        require_roles([UserRole.SUPER_ADMIN, UserRole.TENANT_ADMIN, UserRole.SCHOOL_ADMIN, UserRole.PRINCIPAL])
    ),
    db: AsyncSession = Depends(get_db),
):
    """Deep-merges white-label branding, dynamic UI presets, CMS/admissions configs, or operational rules."""
    school = await _load_school_with_group(current_school, db)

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
        school.custom_domain = payload.custom_domain.strip().lower() or None

    if payload.school_type is not None:
        school.school_type = payload.school_type

    if branding_patch:
        school.branding = apply_jsonb_patch(school.branding, branding_patch)

    if settings_patch:
        school.settings = apply_jsonb_patch(school.settings, settings_patch)

    if payload.apply_to_all_branches and school.school_group:
        if current_user.role not in (UserRole.TENANT_ADMIN, UserRole.SUPER_ADMIN):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the Group Proprietor (TENANT_ADMIN) or SUPER_ADMIN can push branding to all campuses.",
            )

        group = school.school_group
        if branding_patch:
            group.branding = apply_jsonb_patch(group.branding, branding_patch)
        if settings_patch:
            group.settings = apply_jsonb_patch(group.settings, settings_patch)

        branches_res = await db.execute(select(School).where(School.school_group_id == group.id))
        for branch in branches_res.scalars().all():
            if branding_patch:
                branch.branding = apply_jsonb_patch(branch.branding, branding_patch)
            if settings_patch:
                branch.settings = apply_jsonb_patch(branch.settings, settings_patch)

    await db.commit()
    await db.refresh(school)
    school = await _load_school_with_group(school, db)
    return SchoolConfigResponse.model_validate(school)