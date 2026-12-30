# app/services/storage.py

import asyncio
import os
import re
import uuid
from typing import Optional

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException, status

from app.core.config import settings


def sanitize_filename(filename: str) -> str:
    base = os.path.basename(filename or "upload.xlsx")
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._")
    return (cleaned or "upload.xlsx")[:120]


class S3StorageService:
    """Private S3 / Cloudflare R2 wrapper. No public ACLs; all downloads/uploads use presigned URLs."""

    @staticmethod
    def _build_client():
        missing = [
            name
            for name, val in (
                ("S3_BUCKET_NAME", settings.S3_BUCKET_NAME),
                ("S3_ACCESS_KEY_ID", settings.S3_ACCESS_KEY_ID),
                ("S3_SECRET_ACCESS_KEY", settings.S3_SECRET_ACCESS_KEY),
            )
            if not val
        ]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Private object storage is not configured. Missing: {', '.join(missing)}.",
            )

        kwargs = {
            "service_name": "s3",
            "region_name": settings.S3_REGION or "auto",
            "aws_access_key_id": settings.S3_ACCESS_KEY_ID,
            "aws_secret_access_key": settings.S3_SECRET_ACCESS_KEY,
            "config": Config(
                signature_version="s3v4",
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        }
        if settings.S3_ENDPOINT_URL:
            kwargs["endpoint_url"] = settings.S3_ENDPOINT_URL.rstrip("/")

        return boto3.client(**kwargs)

    @staticmethod
    def build_import_object_key(school_id: uuid.UUID, job_id: uuid.UUID, filename: str) -> str:
        safe_name = sanitize_filename(filename)
        return f"imports/{school_id}/{job_id}/source_{safe_name}"

    @staticmethod
    def build_error_report_key(school_id: uuid.UUID, job_id: uuid.UUID) -> str:
        return f"imports/{school_id}/{job_id}/failed_rows.csv"

    @classmethod
    async def upload_bytes(cls, key: str, data: bytes, content_type: str) -> None:
        client = cls._build_client()

        def _put() -> None:
            client.put_object(
                Bucket=settings.S3_BUCKET_NAME,
                Key=key,
                Body=data,
                ContentType=content_type,
            )

        try:
            await asyncio.to_thread(_put)
        except (ClientError, BotoCoreError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Failed to upload file to private storage: {exc}",
            )

    @classmethod
    async def generate_presigned_get_url(
        cls,
        key: str,
        expires_in: Optional[int] = None,
        download_filename: Optional[str] = None,
    ) -> str:
        client = cls._build_client()
        ttl = expires_in or settings.S3_PRESIGNED_URL_TTL_SECONDS
        params = {"Bucket": settings.S3_BUCKET_NAME, "Key": key}
        if download_filename:
            safe_dl = sanitize_filename(download_filename)
            params["ResponseContentDisposition"] = f'attachment; filename="{safe_dl}"'

        def _sign() -> str:
            return client.generate_presigned_url(
                ClientMethod="get_object",
                Params=params,
                ExpiresIn=ttl,
            )

        try:
            return await asyncio.to_thread(_sign)
        except (ClientError, BotoCoreError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Failed to sign download URL: {exc}",
            )

    @classmethod
    async def generate_presigned_put_url(
        cls,
        key: str,
        content_type: str = "text/csv",
        expires_in: Optional[int] = None,
    ) -> str:
        client = cls._build_client()
        ttl = expires_in or settings.S3_BOT_URL_TTL_SECONDS
        params = {
            "Bucket": settings.S3_BUCKET_NAME,
            "Key": key,
            "ContentType": content_type,
        }

        def _sign() -> str:
            return client.generate_presigned_url(
                ClientMethod="put_object",
                Params=params,
                ExpiresIn=ttl,
            )

        try:
            return await asyncio.to_thread(_sign)
        except (ClientError, BotoCoreError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Failed to sign upload URL: {exc}",
            )