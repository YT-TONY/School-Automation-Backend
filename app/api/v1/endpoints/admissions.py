# app/api/v1/endpoints/admissions.py

import copy
import re
import secrets
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.database import get_db
from app.core.security import require_roles
from app.core.tenant import get_current_school, require_tenant_id
from app.models.admission import AdmissionAppointment, AdmissionAppointmentStatus
from app.models.school import School, SchoolGroup
from app.models.user import User, UserRole
from app.schemas.admission import (
    AdmissionAppointmentCreate,
    AdmissionAppointmentResponse,
    AdmissionAppointmentStatusUpdate,
)

router = APIRouter()

ADMISSION_ADMIN_ROLES = [
    UserRole.SUPER_ADMIN,
    UserRole.TENANT_ADMIN,
    UserRole.SCHOOL_ADMIN,
    UserRole.BRANCH_ADMIN,
    UserRole.PRINCIPAL,
    UserRole.VICE_PRINCIPAL_ADMIN,
    UserRole.VICE_PRINCIPAL_ACADEMIC,
]


async def _generate_application_ref(branch_code: str, db: AsyncSession) -> str:
    prefix = re.sub(r"[^A-Za-z0-9]", "", branch_code or "MAIN").upper()[:8] or "MAIN"
    year = datetime.now(timezone.utc).year
    for _ in range(10):
        candidate = f"ADM-{prefix}-{year}-{secrets.token_hex(3).upper()}"
        exists = await db.execute(
            select(AdmissionAppointment.id).where(AdmissionAppointment.application_ref == candidate)
        )
        if not exists.scalars().first():
            return candidate
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Could not generate a unique application reference. Please retry.",
    )


@router.post(
    "/appointments",
    response_model=AdmissionAppointmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def book_admission_assessment_appointment(
    payload: AdmissionAppointmentCreate,
    current_school: School = Depends(get_current_school),
    db: AsyncSession = Depends(get_db),
):
    """
    Public assessment booking endpoint called from /admissions.
    Locks the owning School (or SchoolGroup) row with SELECT ... FOR UPDATE before decrementing seatsRemaining.
    """
    locked_school = (
        await db.execute(select(School).where(School.id == current_school.id).with_for_update())
    ).scalars().first()
    if not locked_school:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="School campus not found.")

    school_settings = copy.deepcopy(locked_school.settings or {})
    school_admissions = school_settings.get("admissions_config") or {}

    locked_group: Optional[SchoolGroup] = None
    group_admissions: dict = {}
    if locked_school.school_group_id:
        locked_group = (
            await db.execute(
                select(SchoolGroup)
                .where(SchoolGroup.id == locked_school.school_group_id)
                .with_for_update()
            )
        ).scalars().first()
        if locked_group:
            group_admissions = copy.deepcopy((locked_group.settings or {}).get("admissions_config") or {})

    # Determine effective isOpen and session
    is_open = school_admissions.get("isOpen")
    if is_open is None:
        is_open = group_admissions.get("isOpen", False)
    if not is_open:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Admissions are currently closed for this campus.",
        )

    academic_session = school_admissions.get("academicSession") or group_admissions.get("academicSession")

    # Find which row actually owns assessmentSlots so seat decrements hit the right JSONB object
    owner = locked_school
    owner_settings = school_settings
    owner_admissions = copy.deepcopy(school_admissions)
    if "assessmentSlots" not in school_admissions and "assessmentSlots" in group_admissions and locked_group:
        owner = locked_group
        owner_settings = copy.deepcopy(locked_group.settings or {})
        owner_admissions = copy.deepcopy(group_admissions)

    slots = owner_admissions.get("assessmentSlots") or []
    target_idx: Optional[int] = None
    for idx, slot in enumerate(slots):
        if isinstance(slot, dict) and str(slot.get("id")) == payload.slot_id:
            target_idx = idx
            break

    if target_idx is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Assessment slot '{payload.slot_id}' was not found.",
        )

    slot_obj = dict(slots[target_idx])
    seats_remaining = slot_obj.get("seatsRemaining")
    if seats_remaining is not None:
        seats_int = int(seats_remaining)
        if seats_int <= 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This assessment slot is fully booked. Please select another date.",
            )
        seats_int -= 1
        slot_obj["seatsRemaining"] = seats_int
        slots[target_idx] = slot_obj
        owner_admissions["assessmentSlots"] = slots
        owner_settings["admissions_config"] = owner_admissions
        owner.settings = owner_settings  # Reassign new dict so SQLAlchemy marks JSONB dirty
        seats_remaining = seats_int

    app_ref = await _generate_application_ref(locked_school.branch_code, db)

    appointment = AdmissionAppointment(
        school_id=locked_school.id,
        school_group_id=locked_school.school_group_id,
        application_ref=app_ref,
        academic_session=academic_session,
        slot_id=payload.slot_id,
        slot_snapshot={
            "id": slot_obj.get("id"),
            "dateLabel": slot_obj.get("dateLabel"),
            "isoDate": slot_obj.get("isoDate"),
            "timeWindow": slot_obj.get("timeWindow"),
            "venue": slot_obj.get("venue"),
        },
        applicant_first_name=payload.applicant_first_name.strip(),
        applicant_last_name=payload.applicant_last_name.strip(),
        applicant_middle_name=payload.applicant_middle_name.strip() if payload.applicant_middle_name else None,
        target_class=payload.target_class.strip(),
        boarding_preference=payload.boarding_preference.strip() if payload.boarding_preference else None,
        date_of_birth=payload.date_of_birth,
        gender=payload.gender.strip() if payload.gender else None,
        previous_school=payload.previous_school.strip() if payload.previous_school else None,
        parent_full_name=payload.parent_full_name.strip(),
        parent_email=str(payload.parent_email).lower(),
        parent_phone=payload.parent_phone.strip(),
        selected_addon_ids=payload.selected_addon_ids,
        estimated_fee_total=payload.estimated_fee_total,
        notes=payload.notes,
        status=AdmissionAppointmentStatus.BOOKED,
    )
    db.add(appointment)
    await db.commit()
    await db.refresh(appointment)

    resp = AdmissionAppointmentResponse.model_validate(appointment)
    resp.seats_remaining = seats_remaining
    return resp


@router.get("/appointments", response_model=List[AdmissionAppointmentResponse])
async def list_admission_appointments(
    appointment_status: Optional[AdmissionAppointmentStatus] = Query(default=None, alias="status"),
    slot_id: Optional[str] = Query(default=None),
    academic_session: Optional[str] = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    tenant_id: uuid.UUID = Depends(require_tenant_id),
    current_user: User = Depends(require_roles(ADMISSION_ADMIN_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    query = select(AdmissionAppointment).where(AdmissionAppointment.school_id == tenant_id)
    if appointment_status is not None:
        query = query.where(AdmissionAppointment.status == appointment_status)
    if slot_id:
        query = query.where(AdmissionAppointment.slot_id == slot_id)
    if academic_session:
        query = query.where(AdmissionAppointment.academic_session == academic_session)

    query = query.order_by(AdmissionAppointment.created_at.desc()).offset(skip).limit(limit)
    res = await db.execute(query)
    return [AdmissionAppointmentResponse.model_validate(row) for row in res.scalars().all()]


@router.patch("/appointments/{appointment_id}/status", response_model=AdmissionAppointmentResponse)
async def update_admission_appointment_status(
    appointment_id: uuid.UUID,
    payload: AdmissionAppointmentStatusUpdate,
    tenant_id: uuid.UUID = Depends(require_tenant_id),
    current_user: User = Depends(require_roles(ADMISSION_ADMIN_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(
        select(AdmissionAppointment).where(
            AdmissionAppointment.id == appointment_id,
            AdmissionAppointment.school_id == tenant_id,
        )
    )
    appointment = res.scalars().first()
    if not appointment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Appointment not found.")

    appointment.status = payload.status
    await db.commit()
    await db.refresh(appointment)
    return AdmissionAppointmentResponse.model_validate(appointment)