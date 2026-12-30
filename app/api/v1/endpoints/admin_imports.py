# app/api/v1/endpoints/admin_imports.py

import asyncio
import csv
import io
import json
import logging
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import httpx
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import RedirectResponse
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.database import AsyncSessionLocal, get_db
from app.core.security import create_access_token, get_password_hash, require_roles
from app.models.onboarding_job import (
    OnboardingHandoffStatus,
    OnboardingJob,
    OnboardingJobRecipient,
    OnboardingJobStatus,
    OnboardingRecipientStatus,
)
from app.models.school import School
from app.models.user import User, UserRole
from app.schemas.onboarding_job import (
    OnboardingJobResponse,
    PtaActivationLinkResponse,
    UnactivatedExportRequest,
    UnactivatedExportResponse,
    WhatsAppHandoffRequest,
    WhatsAppHandoffResponse,
)
from app.services.bot_connector import dispatch_bot_webhook
from app.services.storage import S3StorageService
from app.services.whatsapp import WhatsAppBotService

logger = logging.getLogger(__name__)

school_imports_router = APIRouter()
imports_router = APIRouter()

SUPER_ADMIN_ROLE = [UserRole.SUPER_ADMIN]

USER_PASSWORD_FIELD = "hashed_password"

ALLOWED_EXTENSIONS = {".xlsx", ".csv"}
ALLOWED_CONTENT_TYPES = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "text/csv",
    "application/csv",
    "text/plain",
    "application/octet-stream",
}

_TEMP_PW_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # Excludes ambiguous 0/O/1/I


def _generate_temp_password() -> str:
    p1 = "".join(secrets.choice(_TEMP_PW_ALPHABET) for _ in range(4))
    p2 = "".join(secrets.choice(_TEMP_PW_ALPHABET) for _ in range(4))
    return f"NIX-{p1}-{p2}"


def _build_school_portal_base_url(school: School) -> str:
    if school.custom_domain:
        return f"https://{school.custom_domain.rstrip('/')}"
    if school.subdomain:
        return f"https://{school.subdomain}.{settings.PORTAL_BASE_DOMAIN.lstrip('.')}"
    return settings.BACKEND_PUBLIC_BASE_URL.rstrip("/")


def _extract_headers_sync(raw_file: bytes, ext: str) -> List[str]:
    """Reads only the header row with minimal RAM for immediate frontend column mapping."""
    if ext == ".csv":
        text = raw_file.decode("utf-8-sig", errors="replace")
        reader = csv.reader(io.StringIO(text))
        for row in reader:
            cleaned = [str(cell).strip() for cell in row if cell is not None and str(cell).strip()]
            if cleaned:
                return cleaned
        return []

    try:
        from openpyxl import load_workbook
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="openpyxl is required to inspect .xlsx headers. Install it with `pip install openpyxl`.",
        )

    wb = load_workbook(io.BytesIO(raw_file), read_only=True, data_only=True)
    try:
        ws = wb.active
        for row in ws.iter_rows(min_row=1, max_row=10, values_only=True):
            cleaned = [str(cell).strip() for cell in row if cell is not None and str(cell).strip()]
            if cleaned:
                return cleaned
        return []
    finally:
        wb.close()


def _build_unactivated_xlsx_sync(rows: List[Tuple[str, str, str, str, str, str, str]]) -> bytes:
    """
    Generates an in-memory .xlsx sheet containing freshly generated temp passwords
    for unactivated accounts. Never persisted in PostgreSQL.
    """
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="openpyxl is required to export .xlsx files. Install it with `pip install openpyxl`.",
        )

    wb = Workbook()
    ws = wb.active
    ws.title = "Unactivated Accounts"

    headers = [
        "Login ID",
        "Full Name",
        "Phone",
        "Role",
        "Ward(s)",
        "Temporary Password",
        "Portal Login URL",
        "Action Required",
    ]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)

    for login_id, full_name, phone, role, wards, temp_pw, login_url in rows:
        ws.append([
            login_id,
            full_name,
            phone,
            role,
            wards,
            temp_pw,
            login_url,
            "Change password on first login",
        ])

    for col_letter, width in zip("ABCDEFGH", (20, 28, 18, 12, 34, 18, 36, 30)):
        ws.column_dimensions[col_letter].width = width

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def _safe_presign(key: Optional[str], download_filename: str) -> Optional[str]:
    if not key:
        return None
    try:
        return await S3StorageService.generate_presigned_get_url(
            key=key,
            download_filename=download_filename,
        )
    except HTTPException:
        return None


async def _serialize_job(job: OnboardingJob) -> OnboardingJobResponse:
    short_id = str(job.id)[:8]
    return OnboardingJobResponse(
        job_id=job.id,
        school_id=job.school_id,
        school_group_id=job.school_group_id,
        branch_id=job.branch_id,
        uploaded_by=job.uploaded_by,
        file_name=job.file_name,
        file_size_bytes=job.file_size_bytes,
        column_mapping=job.column_mapping or {},
        auto_create_classes=job.auto_create_classes,
        status=job.status,
        handoff_status=job.handoff_status,
        handoff_dispatched_at=job.handoff_dispatched_at,
        total_rows=job.total_rows,
        processed_rows=job.processed_rows,
        created_students=job.created_students,
        updated_students=job.updated_students,
        created_parents=job.created_parents,
        linked_siblings=job.linked_siblings,
        failed_count=job.failed_count,
        error_report_url=await _safe_presign(job.error_report_url, f"failed_rows_{short_id}.csv"),
        slips_csv_url=await _safe_presign(job.slips_csv_key, f"login_slips_{short_id}.csv"),
        unactivated_xlsx_url=await _safe_presign(
            job.unactivated_xlsx_key, f"unactivated_temp_passwords_{short_id}.xlsx"
        ),
        preview_summary=job.preview_summary,
        summary_metadata=job.summary_metadata,
        webhook_delivered=job.webhook_delivered,
        webhook_last_status_code=job.webhook_last_status_code,
        error_message=job.error_message,
        created_at=job.created_at,
        updated_at=job.updated_at,
        completed_at=job.completed_at,
    )


async def _build_bot_webhook_payload(job: OnboardingJob, school: School, event_name: str) -> dict:
    base_url = settings.BACKEND_PUBLIC_BASE_URL.rstrip("/")
    error_key = f"imports/{school.id}/{job.id}/failed_rows.csv"
    slips_key = f"imports/{school.id}/{job.id}/slips.csv"

    file_download_url = await S3StorageService.generate_presigned_get_url(
        key=job.file_url,
        expires_in=settings.S3_BOT_URL_TTL_SECONDS,
    )
    error_upload_url = await S3StorageService.generate_presigned_put_url(
        key=error_key,
        content_type="text/csv",
        expires_in=settings.S3_BOT_URL_TTL_SECONDS,
    )
    slips_upload_url = await S3StorageService.generate_presigned_put_url(
        key=slips_key,
        content_type="text/csv",
        expires_in=settings.S3_BOT_URL_TTL_SECONDS,
    )

    return {
        "event": event_name,
        "job_id": str(job.id),
        "school_id": str(school.id),
        "school_group_id": str(school.school_group_id) if school.school_group_id else None,
        "branch_id": str(job.branch_id) if job.branch_id else str(school.id),
        "school_name": school.name,
        "branch_code": school.branch_code,
        "file_s3_key": job.file_url,
        "file_download_url": file_download_url,
        "error_report_key": error_key,
        "error_report_upload_url": error_upload_url,
        "slips_csv_key": slips_key,
        "slips_csv_upload_url": slips_upload_url,
        "file_name": job.file_name,
        "content_type": job.content_type,
        "column_mapping": job.column_mapping or {},
        "auto_create_classes": job.auto_create_classes,
        "progress_callback_url": f"{base_url}/api/v1/connectors/onboarding/jobs/{job.id}/progress",
        "recipients_callback_url": f"{base_url}/api/v1/connectors/onboarding/jobs/{job.id}/recipients",
        "refresh_urls_endpoint": f"{base_url}/api/v1/connectors/onboarding/jobs/{job.id}/refresh-urls",
    }


def _parse_column_mapping(raw_mapping: Optional[str]) -> Dict[str, str]:
    if not raw_mapping or not raw_mapping.strip():
        return {}
    try:
        parsed = json.loads(raw_mapping)
    except json.JSONDecodeError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="column_mapping must be a valid JSON object mapping canonical fields to sheet headers.",
        )
    if not isinstance(parsed, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="column_mapping must be a flat JSON object of string keys to string values.",
        )
    return parsed


async def _read_validated_upload(file: UploadFile) -> Tuple[str, str, str, bytes]:
    filename = file.filename or "upload.xlsx"
    ext = os.path.splitext(filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .xlsx and .csv files are supported.",
        )
    if file.content_type and file.content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file content type: {file.content_type}",
        )

    max_bytes = settings.MAX_IMPORT_FILE_SIZE_MB * 1024 * 1024
    chunks: List[bytes] = []
    total_bytes = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File exceeds the {settings.MAX_IMPORT_FILE_SIZE_MB}MB upload limit.",
            )
        chunks.append(chunk)

    if total_bytes == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")

    content_type = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if ext == ".xlsx"
        else "text/csv"
    )
    return filename[:255], ext, content_type, b"".join(chunks)


async def _serve_private_csv_or_xlsx(key: Optional[str], download_filename: str, redirect: bool):
    if not key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{download_filename} has not been generated for this job yet.",
        )
    url = await S3StorageService.generate_presigned_get_url(
        key=key,
        download_filename=download_filename,
    )
    if redirect:
        return RedirectResponse(url=url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)
    return {
        "download_url": url,
        "file_name": download_filename,
        "expires_in_seconds": settings.S3_PRESIGNED_URL_TTL_SECONDS,
    }


# --- 1. Dry-Run Preview & Header Detection ---

@school_imports_router.post(
    "/{school_id}/imports/preview",
    response_model=OnboardingJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def preview_bulk_onboarding_import(
    school_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    column_mapping: Optional[str] = Form(default=None),
    auto_create_classes: bool = Form(default=False),
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    """
    Uploads .xlsx/.csv to private S3/R2, extracts header names immediately for column mapping,
    and dispatches a dry-run validation job to the standalone onboarding bot.
    """
    school = (await db.execute(select(School).where(School.id == school_id))).scalars().first()
    if not school:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="School campus not found.")

    filename, ext, content_type, raw_file = await _read_validated_upload(file)
    parsed_mapping = _parse_column_mapping(column_mapping)
    detected_headers = await asyncio.to_thread(_extract_headers_sync, raw_file, ext)

    job_id = uuid.uuid4()
    s3_key = S3StorageService.build_import_object_key(school.id, job_id, filename)
    await S3StorageService.upload_bytes(key=s3_key, data=raw_file, content_type=content_type)

    job = OnboardingJob(
        id=job_id,
        school_id=school.id,
        school_group_id=school.school_group_id,
        branch_id=school.id,
        uploaded_by=current_user.id,
        file_name=filename,
        file_url=s3_key,
        content_type=content_type,
        file_size_bytes=len(raw_file),
        column_mapping=parsed_mapping,
        auto_create_classes=auto_create_classes,
        status=OnboardingJobStatus.VALIDATING,
        handoff_status=OnboardingHandoffStatus.NOT_SENT,
        preview_summary={"detected_headers": detected_headers},
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    webhook_payload = await _build_bot_webhook_payload(job, school, "onboarding.import.preview")
    delivered, status_code, err = await dispatch_bot_webhook(
        app_state=request.app.state,
        target_url=settings.ONBOARDING_BOT_WEBHOOK_URL,
        event_name="onboarding.import.preview",
        payload=webhook_payload,
    )
    job.webhook_delivered = delivered
    job.webhook_last_status_code = status_code
    job.error_message = err
    await db.commit()
    await db.refresh(job)

    return await _serialize_job(job)


# --- 2. Start Actual Onboarding Bot Job (supports reusing preview job_id or direct upload) ---

@school_imports_router.post(
    "/{school_id}/imports",
    response_model=OnboardingJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_bulk_onboarding_import(
    school_id: uuid.UUID,
    request: Request,
    file: Optional[UploadFile] = File(default=None),
    job_id: Optional[uuid.UUID] = Form(default=None),
    column_mapping: Optional[str] = Form(default=None),
    auto_create_classes: bool = Form(default=False),
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    """Starts the standalone onboarding bot with confirmed column mapping (reusing preview job_id or new upload)."""
    school = (await db.execute(select(School).where(School.id == school_id))).scalars().first()
    if not school:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="School campus not found.")

    parsed_mapping = _parse_column_mapping(column_mapping)

    if job_id is not None:
        job = (
            await db.execute(
                select(OnboardingJob)
                .where(OnboardingJob.id == job_id, OnboardingJob.school_id == school_id)
                .with_for_update()
            )
        ).scalars().first()
        if not job:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Preview import job not found.")
        if job.status not in (OnboardingJobStatus.VALIDATING, OnboardingJobStatus.READY):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot start job from status '{job.status.value}'.",
            )
        if parsed_mapping:
            job.column_mapping = parsed_mapping
        job.auto_create_classes = auto_create_classes
        job.status = OnboardingJobStatus.PENDING
        job.error_message = None
        await db.commit()
        await db.refresh(job)
    else:
        if file is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Provide either a preview job_id or upload an .xlsx/.csv file.",
            )
        filename, _, content_type, raw_file = await _read_validated_upload(file)
        new_job_id = uuid.uuid4()
        s3_key = S3StorageService.build_import_object_key(school.id, new_job_id, filename)
        await S3StorageService.upload_bytes(key=s3_key, data=raw_file, content_type=content_type)

        job = OnboardingJob(
            id=new_job_id,
            school_id=school.id,
            school_group_id=school.school_group_id,
            branch_id=school.id,
            uploaded_by=current_user.id,
            file_name=filename,
            file_url=s3_key,
            content_type=content_type,
            file_size_bytes=len(raw_file),
            column_mapping=parsed_mapping,
            auto_create_classes=auto_create_classes,
            status=OnboardingJobStatus.PENDING,
            handoff_status=OnboardingHandoffStatus.NOT_SENT,
        )
        db.add(job)
        await db.commit()
        await db.refresh(job)

    webhook_payload = await _build_bot_webhook_payload(job, school, "onboarding.import.start")
    delivered, status_code, err = await dispatch_bot_webhook(
        app_state=request.app.state,
        target_url=settings.ONBOARDING_BOT_WEBHOOK_URL,
        event_name="onboarding.import.start",
        payload=webhook_payload,
    )
    job.webhook_delivered = delivered
    job.webhook_last_status_code = status_code
    job.error_message = err
    await db.commit()
    await db.refresh(job)

    return await _serialize_job(job)


@school_imports_router.get("/{school_id}/imports", response_model=List[OnboardingJobResponse])
async def list_school_import_jobs(
    school_id: uuid.UUID,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    res = await db.execute(
        select(OnboardingJob)
        .where(OnboardingJob.school_id == school_id)
        .order_by(OnboardingJob.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return [await _serialize_job(j) for j in res.scalars().all()]


# --- 3. Polling & Artifact Downloads ---

@imports_router.get("/{job_id}", response_model=OnboardingJobResponse)
async def get_onboarding_import_job(
    job_id: uuid.UUID,
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    job = (await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id))).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")
    return await _serialize_job(job)


@imports_router.get("/{job_id}/errors.csv")
async def download_import_errors_csv(
    job_id: uuid.UUID,
    redirect: bool = Query(default=True),
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    job = (await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id))).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")
    return await _serve_private_csv_or_xlsx(job.error_report_url, f"failed_rows_{str(job.id)[:8]}.csv", redirect)


@imports_router.get("/{job_id}/slips.csv")
async def download_import_slips_csv(
    job_id: uuid.UUID,
    redirect: bool = Query(default=True),
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    job = (await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id))).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")
    return await _serve_private_csv_or_xlsx(job.slips_csv_key, f"login_slips_{str(job.id)[:8]}.csv", redirect)


@imports_router.get("/{job_id}/unactivated.xlsx")
async def download_unactivated_temp_passwords_xlsx(
    job_id: uuid.UUID,
    redirect: bool = Query(default=True),
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    job = (await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id))).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")
    return await _serve_private_csv_or_xlsx(
        job.unactivated_xlsx_key, f"unactivated_temp_passwords_{str(job.id)[:8]}.xlsx", redirect
    )


# --- 4. Hybrid Handoff Phase 1: Safe Generic PTA Activation Link ---

@imports_router.get("/{job_id}/pta-link", response_model=PtaActivationLinkResponse)
async def get_pta_activation_link(
    job_id: uuid.UUID,
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns a safe generic self-service activation link for the Tenant Admin to share on the PTA platform
    (never embeds personal one-time tokens) plus live activation progress counts for this batch.
    """
    job = (await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id))).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")

    school = (await db.execute(select(School).where(School.id == job.school_id))).scalars().first()
    if not school:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="School campus not found.")

    rows = (
        await db.execute(
            select(OnboardingJobRecipient.activation_status, User.must_change_password)
            .join(User, User.id == OnboardingJobRecipient.user_id)
            .where(OnboardingJobRecipient.job_id == job.id, User.is_active.is_(True))
        )
    ).all()

    total_recipients = len(rows)
    activated_count = sum(1 for _, must_change in rows if not must_change)
    pending_count = total_recipients - activated_count
    temp_issued_count = sum(
        1
        for rec_status, must_change in rows
        if must_change and rec_status == OnboardingRecipientStatus.TEMP_PASSWORD_ISSUED
    )

    portal_url = _build_school_portal_base_url(school)
    pta_url = f"{portal_url}/activate"
    message = (
        f"Dear Parents/Guardians, the {school.name} portal accounts are ready. "
        f"Please activate your account here: {pta_url} "
        f"using your registered phone number to create your password. "
        f"If you need help activating, contact the school office."
    )

    return PtaActivationLinkResponse(
        job_id=job.id,
        school_id=school.id,
        school_name=school.name,
        pta_activation_url=pta_url,
        suggested_message=message,
        total_recipients=total_recipients,
        activated_count=activated_count,
        pending_activation_count=pending_count,
        temp_password_issued_count=temp_issued_count,
    )


# --- 5. Hybrid Handoff Phase 2: Move Unactivated Accounts to Temp-Password Excel Sheet ---

@imports_router.post("/{job_id}/unactivated/export", response_model=UnactivatedExportResponse)
async def export_unactivated_users_with_temp_passwords(
    job_id: uuid.UUID,
    payload: UnactivatedExportRequest = Body(default_factory=UnactivatedExportRequest),
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    """
    Finds recipients from this job who have NOT activated yet (User.must_change_password == True),
    rotates them to a freshly generated bcrypt-hashed temp password (still must_change_password=True),
    and exports ONLY those users to a private .xlsx sheet in S3/R2. Zero plaintext passwords hit Postgres.
    """
    job = (
        await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id).with_for_update())
    ).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")
    if job.status not in (OnboardingJobStatus.COMPLETED, OnboardingJobStatus.COMPLETED_WITH_ERRORS):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot export unactivated users while job status is '{job.status.value}'.",
        )

    school = (await db.execute(select(School).where(School.id == job.school_id))).scalars().first()
    if not school:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="School campus not found.")

    total_count_res = await db.execute(
        select(func.count(OnboardingJobRecipient.id)).where(OnboardingJobRecipient.job_id == job.id)
    )
    total_recipients = total_count_res.scalar() or 0

    query = (
        select(OnboardingJobRecipient, User)
        .join(User, User.id == OnboardingJobRecipient.user_id)
        .where(
            OnboardingJobRecipient.job_id == job.id,
            User.is_active.is_(True),
            User.must_change_password.is_(True),
        )
    )
    if payload.role_filter:
        query = query.where(OnboardingJobRecipient.role == payload.role_filter)
    if not payload.include_already_issued:
        query = query.where(
            OnboardingJobRecipient.activation_status != OnboardingRecipientStatus.TEMP_PASSWORD_ISSUED
        )

    query = query.order_by(OnboardingJobRecipient.created_at.asc()).limit(payload.limit)
    matched = (await db.execute(query)).all()

    if not matched:
        return UnactivatedExportResponse(
            job_id=job.id,
            exported_count=0,
            skipped_already_activated=total_recipients,
            download_url=None,
            expires_in_seconds=settings.S3_PRESIGNED_URL_TTL_SECONDS,
            file_name=None,
            note="No eligible unactivated accounts found for this filter.",
        )

    if not hasattr(matched[0][1], USER_PASSWORD_FIELD):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                f"User model has no '{USER_PASSWORD_FIELD}' attribute. "
                "Update USER_PASSWORD_FIELD in admin_imports.py to match app/models/user.py."
            ),
        )

    login_url = f"{_build_school_portal_base_url(school)}/login"
    now = datetime.now(timezone.utc)
    sheet_rows: List[Tuple[str, str, str, str, str, str, str]] = []

    for recipient, user in matched:
        temp_password = _generate_temp_password()
        hashed = await asyncio.to_thread(get_password_hash, temp_password)
        setattr(user, USER_PASSWORD_FIELD, hashed)
        user.must_change_password = True

        recipient.activation_status = OnboardingRecipientStatus.TEMP_PASSWORD_ISSUED
        recipient.temp_password_issued_at = now

        wards_label = ", ".join(recipient.ward_names or [])
        sheet_rows.append((
            recipient.login_id,
            recipient.full_name,
            recipient.phone or "",
            recipient.role,
            wards_label,
            temp_password,
            login_url,
        ))

    xlsx_bytes = await asyncio.to_thread(_build_unactivated_xlsx_sync, sheet_rows)
    stamp = now.strftime("%Y%m%d_%H%M%S")
    file_name = f"unactivated_temp_passwords_{str(job.id)[:8]}_{stamp}.xlsx"
    xlsx_key = f"temp-exports/unactivated/{school.id}/{job.id}/{file_name}"

    await S3StorageService.upload_bytes(
        key=xlsx_key,
        data=xlsx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    job.unactivated_xlsx_key = xlsx_key
    await db.commit()

    download_url = await S3StorageService.generate_presigned_get_url(
        key=xlsx_key,
        download_filename=file_name,
    )

    return UnactivatedExportResponse(
        job_id=job.id,
        exported_count=len(sheet_rows),
        skipped_already_activated=max(0, total_recipients - len(sheet_rows)),
        download_url=download_url,
        expires_in_seconds=settings.S3_PRESIGNED_URL_TTL_SECONDS,
        file_name=file_name,
        note=(
            "Temp passwords are hashed in PostgreSQL and must be changed on first login. "
            "Configure an S3/R2 lifecycle rule on the 'temp-exports/unactivated/' prefix to auto-delete after 1-3 days."
        ),
    )


# --- 6. Direct Template Dispatch via Internal WhatsAppBotService ---

async def _run_whatsapp_handoff_batch(
    job_id: uuid.UUID,
    phone_number_id: str,
    access_token: str,
    school_title: str,
    template_name: str,
    language_code: str,
    dispatch_items: List[dict],
) -> None:
    sent_recipient_ids: List[uuid.UUID] = []
    failed_user_ids: List[str] = []
    delay = max(0.0, float(settings.WHATSAPP_DISPATCH_DELAY_SECONDS))

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            for idx, item in enumerate(dispatch_items):
                components = [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": WhatsAppBotService.sanitize_template_param(item["full_name"])},
                            {"type": "text", "text": WhatsAppBotService.sanitize_template_param(school_title)},
                            {"type": "text", "text": WhatsAppBotService.sanitize_template_param(item["ward_label"])},
                            {"type": "text", "text": WhatsAppBotService.sanitize_template_param(item["login_id"])},
                        ],
                    },
                    {
                        "type": "button",
                        "sub_type": "url",
                        "index": "0",
                        "parameters": [{"type": "text", "text": item["token"]}],
                    },
                ]
                ok = await WhatsAppBotService.send_template_message(
                    to_phone=item["phone"],
                    template_name=template_name,
                    language_code=language_code,
                    components=components,
                    access_token=access_token,
                    phone_number_id=phone_number_id,
                    client=client,
                )
                if ok:
                    sent_recipient_ids.append(item["recipient_id"])
                else:
                    failed_user_ids.append(str(item["user_id"]))

                if delay and idx < len(dispatch_items) - 1:
                    await asyncio.sleep(delay)

        now = datetime.now(timezone.utc)
        async with AsyncSessionLocal() as db:
            if sent_recipient_ids:
                await db.execute(
                    update(OnboardingJobRecipient)
                    .where(OnboardingJobRecipient.id.in_(sent_recipient_ids))
                    .values(
                        activation_status=OnboardingRecipientStatus.HANDED_OFF,
                        handoff_dispatched_at=now,
                    )
                )

            job = (
                await db.execute(
                    select(OnboardingJob).where(OnboardingJob.id == job_id).with_for_update()
                )
            ).scalars().first()
            if job:
                meta = dict(job.summary_metadata or {})
                meta["whatsapp_handoff"] = {
                    "last_run_at": now.isoformat(),
                    "template_name": template_name,
                    "language_code": language_code,
                    "attempted": len(dispatch_items),
                    "sent": len(sent_recipient_ids),
                    "failed": len(failed_user_ids),
                    "failed_user_ids": failed_user_ids[:50],
                }
                job.summary_metadata = meta

                if sent_recipient_ids and not failed_user_ids:
                    job.handoff_status = OnboardingHandoffStatus.DISPATCHED
                    job.handoff_dispatched_at = now
                    job.error_message = None
                else:
                    job.handoff_status = OnboardingHandoffStatus.READY_FOR_DISPATCH
                    job.error_message = (
                        f"WhatsApp handoff incomplete: {len(sent_recipient_ids)} sent, "
                        f"{len(failed_user_ids)} failed. Re-run handoff to retry unsent recipients."
                    )
                await db.commit()
    except Exception as exc:
        logger.exception("WhatsApp handoff batch failed for job_id=%s", job_id)
        async with AsyncSessionLocal() as db:
            job = (
                await db.execute(
                    select(OnboardingJob).where(OnboardingJob.id == job_id).with_for_update()
                )
            ).scalars().first()
            if job:
                job.handoff_status = OnboardingHandoffStatus.READY_FOR_DISPATCH
                job.error_message = f"WhatsApp handoff batch error: {str(exc)[:250]}"
                await db.commit()


@imports_router.post(
    "/{job_id}/handoff-whatsapp",
    response_model=WhatsAppHandoffResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def handoff_job_to_whatsapp_service(
    job_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    payload: WhatsAppHandoffRequest = Body(default_factory=WhatsAppHandoffRequest),
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    """
    Queues approved Meta WhatsApp template invites directly through WhatsAppBotService
    using the school/group credentials stored in PostgreSQL.
    Only recipients Meta accepts are marked HANDED_OFF, so re-running safely retries failures.
    """
    job = (
        await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id).with_for_update())
    ).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")
    if job.status not in (OnboardingJobStatus.COMPLETED, OnboardingJobStatus.COMPLETED_WITH_ERRORS):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot dispatch WhatsApp invites while job status is '{job.status.value}'.",
        )

    school = (
        await db.execute(
            select(School)
            .options(selectinload(School.school_group))
            .where(School.id == job.school_id)
        )
    ).scalars().first()
    if not school:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="School campus not found.")

    wa_cfg = school.resolve_whatsapp_config()
    phone_number_id = wa_cfg.get("phone_number_id")
    access_token = wa_cfg.get("access_token")
    if not wa_cfg.get("enabled") or not phone_number_id or not access_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="WhatsApp Cloud API is not enabled or configured for this school/group.",
        )

    query = (
        select(OnboardingJobRecipient, User)
        .join(User, User.id == OnboardingJobRecipient.user_id)
        .where(
            OnboardingJobRecipient.job_id == job.id,
            OnboardingJobRecipient.phone.is_not(None),
            User.is_active.is_(True),
        )
    )
    if payload.role_filter:
        query = query.where(OnboardingJobRecipient.role == payload.role_filter)
    if payload.mode == "unactivated_only":
        query = query.where(User.must_change_password.is_(True))
    if not payload.include_already_handed_off:
        query = query.where(
            OnboardingJobRecipient.activation_status != OnboardingRecipientStatus.HANDED_OFF
        )

    matched = (await db.execute(query)).all()
    if not matched:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No eligible recipients with phone numbers matched this handoff request.",
        )

    template_name = payload.template_name or settings.WHATSAPP_TEMPLATE_ONBOARDING_INVITE
    language_code = payload.language_code or settings.WHATSAPP_TEMPLATE_LANGUAGE
    ttl = timedelta(days=payload.activation_token_ttl_days)

    dispatch_items: List[dict] = []
    for recipient, user in matched:
        phone_clean = (recipient.phone or "").strip()
        if not phone_clean:
            continue

        wards = [w.strip() for w in (recipient.ward_names or []) if w and w.strip()]
        ward_label = (
            f"Ward: {', '.join(wards)}"
            if wards
            else ("Student Account" if recipient.role == "STUDENT" else "Parent Account")
        )
        token = create_access_token(
            data={
                "sub": str(user.id),
                "school_id": str(school.id),
                "purpose": "account_activation",
                "jti": str(uuid.uuid4()),
            },
            expires_delta=ttl,
        )
        dispatch_items.append({
            "recipient_id": recipient.id,
            "user_id": user.id,
            "phone": phone_clean,
            "full_name": recipient.full_name,
            "ward_label": ward_label,
            "login_id": recipient.login_id,
            "token": token,
        })

    if not dispatch_items:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No eligible recipients with non-empty phone numbers matched this handoff request.",
        )

    job.handoff_status = OnboardingHandoffStatus.READY_FOR_DISPATCH
    job.error_message = None
    await db.commit()

    background_tasks.add_task(
        _run_whatsapp_handoff_batch,
        job.id,
        phone_number_id,
        access_token,
        school.full_branch_title,
        template_name,
        language_code,
        dispatch_items,
    )

    return WhatsAppHandoffResponse(
        job_id=job.id,
        school_id=school.id,
        handoff_status=job.handoff_status,
        queued_count=len(dispatch_items),
        template_name=template_name,
        language_code=language_code,
        message=(
            f"Queued {len(dispatch_items)} WhatsApp template invite(s). "
            "Poll GET /api/v1/admin/imports/{job_id} for summary_metadata.whatsapp_handoff progress."
        ),
    )


# --- 7. Retry Onboarding Bot Webhook (Preview or Start) ---

@imports_router.post(
    "/{job_id}/retry-webhook",
    response_model=OnboardingJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_onboarding_import_webhook(
    job_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(SUPER_ADMIN_ROLE)),
    db: AsyncSession = Depends(get_db),
):
    """Re-mints presigned S3/R2 URLs and re-sends the preview or start event to the onboarding bot."""
    job = (
        await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id).with_for_update())
    ).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")

    event_map = {
        OnboardingJobStatus.VALIDATING: "onboarding.import.preview",
        OnboardingJobStatus.PENDING: "onboarding.import.start",
    }
    event_name = event_map.get(job.status)
    if not event_name:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Only VALIDATING or PENDING jobs can retry the bot webhook (current: '{job.status.value}').",
        )

    school = (await db.execute(select(School).where(School.id == job.school_id))).scalars().first()
    if not school:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Associated school campus not found.")

    webhook_payload = await _build_bot_webhook_payload(job, school, event_name)
    delivered, status_code, err = await dispatch_bot_webhook(
        app_state=request.app.state,
        target_url=settings.ONBOARDING_BOT_WEBHOOK_URL,
        event_name=event_name,
        payload=webhook_payload,
    )
    job.webhook_delivered = delivered
    job.webhook_last_status_code = status_code
    job.error_message = err
    await db.commit()
    await db.refresh(job)
    return await _serialize_job(job)