# app/api/v1/endpoints/connectors_onboarding.py

import json
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.config import settings
from app.core.database import get_db
from app.models.onboarding_job import (
    OnboardingHandoffStatus,
    OnboardingJob,
    OnboardingJobRecipient,
    OnboardingJobStatus,
)
from app.models.user import User
from app.schemas.onboarding_job import (
    BotJobProgressUpdate,
    BotRecipientsBatchRequest,
    BotRefreshUrlsResponse,
)
from app.services.bot_connector import verify_bot_signature
from app.services.storage import S3StorageService

router = APIRouter()


@router.patch("/jobs/{job_id}/progress", status_code=status.HTTP_200_OK)
async def update_onboarding_job_progress(
    job_id: uuid.UUID,
    request: Request,
    x_bot_signature: Optional[str] = Header(default=None, alias="X-Bot-Signature"),
    db: AsyncSession = Depends(get_db),
):
    """Signed callback for the standalone onboarding bot to push dry-run stats, progress counters & CSV keys."""
    raw_body = await request.body()
    verify_bot_signature(raw_body, x_bot_signature)

    try:
        payload = BotJobProgressUpdate.model_validate(json.loads(raw_body or b"{}"))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid payload: {exc}")

    job = (
        await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id).with_for_update())
    ).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")

    expected_prefix = f"imports/{job.school_id}/{job.id}/"
    for key_field in ("error_report_url", "slips_csv_key"):
        key_val = getattr(payload, key_field)
        if key_val is not None:
            if not key_val.startswith(expected_prefix):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"{key_field} must reside inside this job's private storage prefix.",
                )
            setattr(job, key_field, key_val)

    for field in (
        "status",
        "total_rows",
        "processed_rows",
        "created_students",
        "updated_students",
        "created_parents",
        "linked_siblings",
        "failed_count",
        "preview_summary",
        "error_message",
        "summary_metadata",
    ):
        val = getattr(payload, field)
        if val is not None:
            setattr(job, field, val)

    if payload.status in (
        OnboardingJobStatus.COMPLETED,
        OnboardingJobStatus.COMPLETED_WITH_ERRORS,
        OnboardingJobStatus.FAILED,
    ):
        job.completed_at = job.completed_at or datetime.now(timezone.utc)

    if (
        payload.status in (OnboardingJobStatus.COMPLETED, OnboardingJobStatus.COMPLETED_WITH_ERRORS)
        and job.handoff_status == OnboardingHandoffStatus.NOT_SENT
    ):
        job.handoff_status = OnboardingHandoffStatus.READY_FOR_DISPATCH

    await db.commit()
    return {
        "job_id": str(job.id),
        "status": job.status.value,
        "handoff_status": job.handoff_status.value,
        "processed_rows": job.processed_rows,
        "total_rows": job.total_rows,
        "failed_count": job.failed_count,
    }


@router.post("/jobs/{job_id}/recipients", status_code=status.HTTP_200_OK)
async def register_onboarding_job_recipients(
    job_id: uuid.UUID,
    request: Request,
    x_bot_signature: Optional[str] = Header(default=None, alias="X-Bot-Signature"),
    db: AsyncSession = Depends(get_db),
):
    """
    Idempotent batch endpoint for the onboarding bot to register created/linked user IDs
    (no passwords or tokens!) so Phase 2 unactivated Excel export & WhatsApp handoff work cleanly.
    """
    raw_body = await request.body()
    verify_bot_signature(raw_body, x_bot_signature)

    try:
        payload = BotRecipientsBatchRequest.model_validate(json.loads(raw_body or b"{}"))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid payload: {exc}")

    job = (await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id))).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")

    # Deduplicate within the incoming batch to avoid Postgres ON CONFLICT CardinalityViolationError
    deduped = {item.user_id: item for item in payload.recipients}
    user_ids = list(deduped.keys())

    existing_ids = set(
        (await db.execute(select(User.id).where(User.id.in_(user_ids)))).scalars().all()
    )
    missing = [str(uid) for uid in user_ids if uid not in existing_ids]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown user_id(s) referenced in batch: {missing[:10]}",
        )

    values = [
        {
            "id": uuid.uuid4(),
            "job_id": job.id,
            "school_id": job.school_id,
            "user_id": item.user_id,
            "role": item.role,
            "full_name": item.full_name.strip(),
            "phone": item.phone.strip() if item.phone else None,
            "login_id": item.login_id.strip(),
            "ward_names": item.ward_names,
        }
        for item in deduped.values()
    ]

    insert_stmt = pg_insert(OnboardingJobRecipient).values(values)
    upsert_stmt = insert_stmt.on_conflict_do_update(
        constraint="uq_onboarding_job_recipient",
        set_={
            "full_name": insert_stmt.excluded.full_name,
            "phone": insert_stmt.excluded.phone,
            "login_id": insert_stmt.excluded.login_id,
            "ward_names": insert_stmt.excluded.ward_names,
        },
    )
    await db.execute(upsert_stmt)
    await db.commit()
    return {"job_id": str(job.id), "upserted_count": len(values)}


@router.post("/jobs/{job_id}/refresh-urls", response_model=BotRefreshUrlsResponse)
async def refresh_bot_presigned_urls(
    job_id: uuid.UUID,
    request: Request,
    x_bot_signature: Optional[str] = Header(default=None, alias="X-Bot-Signature"),
    db: AsyncSession = Depends(get_db),
):
    """Mints fresh presigned S3/R2 GET/PUT URLs if a retried import job outlived its URL TTL."""
    raw_body = await request.body()
    verify_bot_signature(raw_body, x_bot_signature)

    job = (await db.execute(select(OnboardingJob).where(OnboardingJob.id == job_id))).scalars().first()
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import job not found.")

    error_key = f"imports/{job.school_id}/{job.id}/failed_rows.csv"
    slips_key = f"imports/{job.school_id}/{job.id}/slips.csv"

    return BotRefreshUrlsResponse(
        job_id=job.id,
        file_s3_key=job.file_url,
        file_download_url=await S3StorageService.generate_presigned_get_url(
            key=job.file_url,
            expires_in=settings.S3_BOT_URL_TTL_SECONDS,
        ),
        error_report_key=error_key,
        error_report_upload_url=await S3StorageService.generate_presigned_put_url(
            key=error_key,
            content_type="text/csv",
            expires_in=settings.S3_BOT_URL_TTL_SECONDS,
        ),
        slips_csv_key=slips_key,
        slips_csv_upload_url=await S3StorageService.generate_presigned_put_url(
            key=slips_key,
            content_type="text/csv",
            expires_in=settings.S3_BOT_URL_TTL_SECONDS,
        ),
        expires_in_seconds=settings.S3_BOT_URL_TTL_SECONDS,
    )