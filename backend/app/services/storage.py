"""Object storage helper (S3 / Cloudflare R2 / Backblaze B2) for signed release artifacts."""
from typing import Optional

from app.core.config import Settings
from app.core.errors import AppError


def _s3_client(settings: Settings):
    if not settings.storage_configured:
        raise AppError("Object storage is not configured.", status_code=503, code="storage_not_configured")
    import boto3
    from botocore.config import Config

    kwargs: dict = {
        "region_name": settings.storage_region or "auto",
        "aws_access_key_id": settings.storage_access_key_id,
        "aws_secret_access_key": settings.storage_secret_access_key,
        "config": Config(signature_version="s3v4"),
    }
    if settings.storage_endpoint_url:
        kwargs["endpoint_url"] = settings.storage_endpoint_url
    return boto3.client("s3", **kwargs)


def presign_download_url(settings: Settings, object_key: str, fallback_url: str = "") -> Optional[str]:
    if fallback_url and not settings.storage_configured:
        return fallback_url
    if settings.storage_public_base_url and object_key:
        return f"{settings.storage_public_base_url.rstrip('/')}/{object_key.lstrip('/')}"
    if settings.storage_configured and object_key:
        client = _s3_client(settings)
        return client.generate_presigned_url(
            "get_object",
            Params={"Bucket": settings.storage_bucket, "Key": object_key},
            ExpiresIn=settings.storage_presign_seconds,
        )
    return fallback_url or None


def presign_upload_url(settings: Settings, object_key: str, content_type: str = "application/octet-stream") -> dict:
    client = _s3_client(settings)
    url = client.generate_presigned_url(
        "put_object",
        Params={"Bucket": settings.storage_bucket, "Key": object_key, "ContentType": content_type},
        ExpiresIn=settings.storage_presign_seconds,
    )
    return {
        "upload_url": url,
        "object_key": object_key,
        "expires_in": settings.storage_presign_seconds,
    }
