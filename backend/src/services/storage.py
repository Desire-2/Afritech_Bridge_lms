"""
Single storage module for R2 (S3-compatible) object storage.

Nothing else in the app talks to boto3 directly — every storage operation
goes through this module.

Configuration (env, never committed):
    R2_ACCOUNT_ID       Cloudflare account id (builds the S3 endpoint)
    R2_ACCESS_KEY_ID    R2 API token access key
    R2_SECRET_ACCESS_KEY R2 API token secret key
    R2_BUCKET           bucket name (default: "lms")

Hard constraints this module is designed around (see docs/r2-cors.json):
  * Presigned URLs support only GET/PUT/HEAD/DELETE (never POST).
  * Presigned URL expiry range is 1s .. 604800s (7 days).
  * Presigned URLs only work against the S3 endpoint, never a custom domain.
  * Server-side uploads use upload_fileobj()/upload_file() so multipart part
    splitting is handled by boto3 (hand-rolled put_object is avoided for
    anything that could exceed ~100 MB).
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from typing import Any, BinaryIO, Dict, Iterable, List, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectionError as BotoConnectionError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Exceptions (callers never import botocore)
# ---------------------------------------------------------------------------


class StorageError(Exception):
    """Base class for app-level storage failures."""

    status_code = 503
    message = "Storage operation failed"


class StorageNotFound(StorageError):
    status_code = 404
    message = "Object not found"


class StoragePermissionDenied(StorageError):
    status_code = 403
    message = "Storage permission denied"


class StorageUnavailable(StorageError):
    status_code = 503
    message = "Storage unavailable"


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_BUCKET = "lms"
PRESIGN_MIN_EXPIRES = 1
PRESIGN_MAX_EXPIRES = 604800  # 7 days — S3 hard limit

# Extension allowlists per media type. Extensions are always taken from the
# server-side generated key, but validated against these sets when a client
# suggests a filename.
ALLOWED_EXTENSIONS: Dict[str, frozenset] = {
    "image": frozenset({"jpg", "jpeg", "png", "webp"}),
    "video": frozenset({"mp4", "webm", "mov"}),
    "document": frozenset({"pdf", "doc", "docx"}),
}

# Declared content types -> (media type, extension)
CONTENT_TYPE_MAP: Dict[str, tuple] = {
    "image/jpeg": ("image", "jpg"),
    "image/png": ("image", "png"),
    "image/webp": ("image", "webp"),
    "video/mp4": ("video", "mp4"),
    "video/webm": ("video", "webm"),
    "video/quicktime": ("video", "mov"),
    "application/pdf": ("document", "pdf"),
    "application/msword": ("document", "doc"),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (
        "document",
        "docx",
    ),
}


class _ClientNotConfigured(StorageUnavailable):
    message = "Storage is not configured (missing R2 environment variables)"


_client = None


def is_configured() -> bool:
    """True when R2 credentials are present in the environment."""
    return bool(
        os.environ.get("R2_ACCOUNT_ID")
        and os.environ.get("R2_ACCESS_KEY_ID")
        and os.environ.get("R2_SECRET_ACCESS_KEY")
    )


def get_bucket() -> str:
    return os.environ.get("R2_BUCKET") or DEFAULT_BUCKET


def build_client():
    """Return a module-level singleton boto3 S3 client.

    The client is created once and reused across requests; boto3 clients are
    thread-safe for the operations used here.
    """
    global _client
    if _client is not None:
        return _client

    account_id = os.environ.get("R2_ACCOUNT_ID", "").strip()
    access_key = os.environ.get("R2_ACCESS_KEY_ID", "").strip()
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()

    if not (account_id and access_key and secret_key):
        raise _ClientNotConfigured(
            "R2_ACCOUNT_ID, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY must be set"
        )

    endpoint = f"https://{account_id}.r2.cloudflarestorage.com"
    config = Config(
        signature_version="s3v4",
        region_name="auto",  # required by boto3, unused by R2
        s3={"addressing_style": "path"},
        connect_timeout=10,
        read_timeout=60,
        retries={"max_attempts": 4, "mode": "standard"},
    )
    _client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=config,
    )
    logger.info("storage.client_initialized endpoint= r2 bucket=%s", get_bucket())
    return _client


def reset_client_for_testing() -> None:
    """Drop the singleton (tests only)."""
    global _client
    _client = None


# ---------------------------------------------------------------------------
# Error translation
# ---------------------------------------------------------------------------


def _translate(exc: Exception) -> StorageError:
    if isinstance(exc, StorageError):
        return exc
    if isinstance(exc, ClientError):
        code = str(exc.response.get("Error", {}).get("Code", ""))
        http = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        if code in ("404", "NoSuchKey", "NoSuchUpload", "NotFound") or http == 404:
            return StorageNotFound(f"Object not found ({code})")
        if code in ("403", "AccessDenied", "SignatureDoesNotMatch") or http == 403:
            return StoragePermissionDenied(f"Access denied ({code})")
        if code in ("SlowDown", "ServiceUnavailable", "InternalError") or http >= 500:
            return StorageUnavailable(f"Storage backend error ({code})")
        return StorageError(f"Storage request failed ({code})")
    if isinstance(
        exc,
        (
            EndpointConnectionError,
            ConnectTimeoutError,
            ReadTimeoutError,
            BotoConnectionError,
            BotoCoreError,
        ),
    ):
        return StorageUnavailable("Could not reach storage endpoint")
    return StorageError(f"Storage operation failed: {type(exc).__name__}")


# ---------------------------------------------------------------------------
# Logging helpers — operation + key prefix only, never secrets/signed URLs.
# Full keys are logged only when they cannot contain a user id.
# ---------------------------------------------------------------------------

_USER_KEY_SEGMENTS = ("submissions", "avatars")


def safe_key_for_log(key: str) -> str:
    """Redact the user-id segment from keys under submissions/ and avatars/."""
    parts = key.split("/")
    if parts and parts[0] in _USER_KEY_SEGMENTS and len(parts) >= 3:
        parts[2] = "<user-redacted>"
        if len(parts) > 4:
            # drop the filename: log only the directory prefix
            return "/".join(parts[:-1]) + "/"
        return "/".join(parts)
    return key


# ---------------------------------------------------------------------------
# Key scheme — build keys here, never string-concatenate at call sites.
# ---------------------------------------------------------------------------

_KEY_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def sanitize_extension(filename: Optional[str], media_type: str) -> str:
    """Validate a client-suggested extension against the media-type allowlist.

    Raises StorageError on missing/unknown extensions. Returns lowercase ext.
    """
    allowed = ALLOWED_EXTENSIONS[media_type]
    ext = ""
    if filename and "." in filename:
        ext = filename.rsplit(".", 1)[-1].strip().lower()
    if not ext or not _KEY_RE.match(ext) or ext not in allowed:
        raise StorageError(
            f"Unsupported extension for {media_type} (allowed: {', '.join(sorted(allowed))})"
        )
    return ext


def validate_key(key: str) -> str:
    """Reject path traversal, leading slashes and control characters."""
    if not key or not isinstance(key, str):
        raise StorageError("Invalid object key")
    if key.startswith("/") or ".." in key or "\\" in key:
        raise StorageError("Invalid object key")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise StorageError("Invalid object key")
    if key.endswith("/"):
        raise StorageError("Invalid object key")
    return key


def make_key(
    kind: str,
    *,
    course_id: Optional[int] = None,
    lesson_id: Optional[int] = None,
    user_id: Optional[int] = None,
    media_type: str,
    filename: Optional[str] = None,
    ext: Optional[str] = None,
) -> str:
    """Build a server-generated object key per the project key scheme.

    The filename is ALWAYS a server-side UUID — a client-supplied filename
    is used only to validate the extension.
    """
    extension = ext or sanitize_extension(filename, media_type)

    def _require(value, name):
        if value is None:
            raise StorageError(f"{name} is required for this key kind")
        return int(value)

    if kind == "cover":
        key = f"courses/{_require(course_id, 'course_id')}/cover/{uuid.uuid4().hex}.{extension}"
    elif kind == "lesson_video":
        key = (
            f"courses/{_require(course_id, 'course_id')}/lessons/"
            f"{_require(lesson_id, 'lesson_id')}/video/{uuid.uuid4().hex}.{extension}"
        )
    elif kind == "lesson_thumbnail":
        key = (
            f"courses/{_require(course_id, 'course_id')}/lessons/"
            f"{_require(lesson_id, 'lesson_id')}/thumbnail/{uuid.uuid4().hex}.{extension}"
        )
    elif kind == "lesson_resource":
        key = (
            f"courses/{_require(course_id, 'course_id')}/lessons/"
            f"{_require(lesson_id, 'lesson_id')}/resources/{uuid.uuid4().hex}.{extension}"
        )
    elif kind == "submission":
        key = (
            f"submissions/{_require(course_id, 'course_id')}/"
            f"{_require(user_id, 'user_id')}/{uuid.uuid4().hex}.{extension}"
        )
    elif kind == "avatar":
        key = f"avatars/{_require(user_id, 'user_id')}/{uuid.uuid4().hex}.{extension}"
    else:
        raise StorageError(f"Unknown media kind: {kind}")

    return validate_key(key)


def prefix_for_delete(kind: str, *, course_id: int, lesson_id: Optional[int] = None, user_id: Optional[int] = None) -> str:
    """Return the object prefix owning all objects for a deletable entity."""
    if kind == "course":
        prefix = f"courses/{int(course_id)}/"
    elif kind == "lesson":
        prefix = f"courses/{int(course_id)}/lessons/{int(lesson_id)}/"
    elif kind == "submission":
        prefix = f"submissions/{int(course_id)}/{int(user_id)}/"
    elif kind == "avatar":
        prefix = f"avatars/{int(user_id)}/"
    else:
        raise StorageError(f"Unknown delete kind: {kind}")
    # prefixes legitimately end with "/", which validate_key rejects for keys
    if ".." in prefix or prefix.startswith("/") or "\\" in prefix:
        raise StorageError("Invalid object prefix")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in prefix):
        raise StorageError("Invalid object prefix")
    return prefix


def _clamp_expires(expires_in: int) -> int:
    try:
        value = int(expires_in)
    except (TypeError, ValueError):
        raise StorageError("expires_in must be an integer") from None
    return max(PRESIGN_MIN_EXPIRES, min(PRESIGN_MAX_EXPIRES, value))


# ---------------------------------------------------------------------------
# Lesson-video URL TTL policy (Phase 4)
# ---------------------------------------------------------------------------

VIDEO_URL_GRACE_SECONDS = 900  # tail time allowed beyond the video duration
VIDEO_URL_MIN_TTL = 3600  # floor for known durations (1h)
VIDEO_URL_DEFAULT_TTL = 14400  # 4h when duration is unknown (agreed default)
VIDEO_URL_MAX_TTL = PRESIGN_MAX_EXPIRES  # never exceed the 7-day presign cap


def video_presign_ttl(duration_seconds: Optional[float]) -> int:
    """TTL for lesson-video presigned GET URLs.

    - Known duration: ``max(duration + 900s grace, 3600s)``, capped at 7 days,
      so playback cannot expire mid-video (plus refresh headroom).
    - Unknown or invalid duration: 4 hours (agreed default).
    """
    if duration_seconds is None:
        ttl = VIDEO_URL_DEFAULT_TTL
    else:
        try:
            ttl = int(float(duration_seconds)) + VIDEO_URL_GRACE_SECONDS
        except (TypeError, ValueError):
            ttl = VIDEO_URL_DEFAULT_TTL
        else:
            ttl = max(VIDEO_URL_MIN_TTL, min(VIDEO_URL_MAX_TTL, ttl))
    return _clamp_expires(ttl)


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


def upload_fileobj(
    fileobj: BinaryIO, key: str, content_type: str, metadata: Optional[dict] = None
) -> None:
    """Stream a file object to R2. Never reads the whole file into memory.

    boto3's upload_fileobj handles multipart splitting automatically.
    """
    validate_key(key)
    client = build_client()
    logger.info("storage.upload_fileobj key=%s content_type=%s", safe_key_for_log(key), content_type)
    try:
        client.upload_fileobj(
            fileobj,
            get_bucket(),
            key,
            ExtraArgs={"ContentType": content_type, **({"Metadata": metadata} if metadata else {})},
        )
    except Exception as exc:  # noqa: BLE001 - translated to app exceptions
        raise _translate(exc) from exc


def upload_bytes(data: bytes, key: str, content_type: str, metadata: Optional[dict] = None) -> None:
    """Upload an in-memory byte payload (small objects only)."""
    validate_key(key)
    client = build_client()
    logger.info("storage.upload_bytes key=%s size=%d", safe_key_for_log(key), len(data))
    try:
        client.put_object(
            Bucket=get_bucket(),
            Key=key,
            Body=data,
            ContentType=content_type,
            **({"Metadata": metadata} if metadata else {}),
        )
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


def presign_get(
    key: str,
    expires_in: int = 3600,
    response_content_disposition: Optional[str] = None,
    response_content_type: Optional[str] = None,
) -> str:
    """Sign a GET URL (ephemeral — never persist it anywhere)."""
    validate_key(key)
    client = build_client()
    expires = _clamp_expires(expires_in)
    params: Dict[str, Any] = {"Bucket": get_bucket(), "Key": key}
    if response_content_disposition:
        params["ResponseContentDisposition"] = response_content_disposition
    if response_content_type:
        params["ResponseContentType"] = response_content_type
    logger.info("storage.presign_get key=%s expires=%d", safe_key_for_log(key), expires)
    try:
        return client.generate_presigned_url(
            "get_object", Params=params, ExpiresIn=expires
        )
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


def presign_put(key: str, content_type: str, expires_in: int = 900) -> str:
    """Sign a PUT URL with the content type baked in.

    Because ContentType is part of the signature, the client cannot upload a
    different type than the one validated server-side.
    """
    validate_key(key)
    client = build_client()
    expires = _clamp_expires(expires_in)
    logger.info("storage.presign_put key=%s expires=%d", safe_key_for_log(key), expires)
    try:
        return client.generate_presigned_url(
            "put_object",
            Params={"Bucket": get_bucket(), "Key": key, "ContentType": content_type},
            ExpiresIn=expires,
        )
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


def head(key: str) -> Optional[Dict[str, Any]]:
    """Return {size, content_type, etag, last_modified} or None if absent."""
    validate_key(key)
    client = build_client()
    logger.debug("storage.head key=%s", safe_key_for_log(key))
    try:
        resp = client.head_object(Bucket=get_bucket(), Key=key)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        http = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        if code in ("404", "NoSuchKey", "NotFound") or http == 404:
            return None
        raise _translate(exc) from exc
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc
    return {
        "size": resp.get("ContentLength", 0),
        "content_type": resp.get("ContentType"),
        "etag": resp.get("ETag", "").strip('"'),
        "last_modified": resp.get("LastModified"),
    }


def delete(key: str) -> bool:
    """Delete a single object. Returns True if it was removed."""
    validate_key(key)
    client = build_client()
    logger.info("storage.delete key=%s", safe_key_for_log(key))
    try:
        client.delete_object(Bucket=get_bucket(), Key=key)
        return True
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


def delete_many(keys: Iterable[str]) -> int:
    """Delete up to 1000 objects per batch. Returns count deleted."""
    client = build_client()
    unique = list(dict.fromkeys(k for k in keys if k))
    for key in unique:
        validate_key(key)
    if not unique:
        return 0
    removed = 0
    try:
        for start in range(0, len(unique), 1000):
            batch = unique[start : start + 1000]
            logger.info("storage.delete_many count=%d first_key=%s", len(batch), safe_key_for_log(batch[0]))
            client.delete_objects(
                Bucket=get_bucket(),
                Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True},
            )
            removed += len(batch)
        return removed
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


def list_prefix(prefix: str, paginator: bool = True) -> List[Dict[str, Any]]:
    """List all objects under a prefix, following every page.

    Never assumes a single page of results.
    """
    if not prefix or ".." in prefix or prefix.startswith("/"):
        raise StorageError("Invalid prefix")
    client = build_client()
    logger.info("storage.list_prefix prefix=%s", prefix)
    objects: List[Dict[str, Any]] = []
    try:
        if paginator:
            pag = client.get_paginator("list_objects_v2")
            for page in pag.paginate(Bucket=get_bucket(), Prefix=prefix):
                for obj in page.get("Contents", []):
                    objects.append(
                        {"key": obj["Key"], "size": obj.get("Size", 0), "last_modified": obj.get("LastModified")}
                    )
        else:
            resp = client.list_objects_v2(Bucket=get_bucket(), Prefix=prefix)
            for obj in resp.get("Contents", []):
                objects.append(
                    {"key": obj["Key"], "size": obj.get("Size", 0), "last_modified": obj.get("LastModified")}
                )
        return objects
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc


def copy(src_key: str, dst_key: str) -> None:
    """Server-side copy (used when re-keying media on replace)."""
    validate_key(src_key)
    validate_key(dst_key)
    client = build_client()
    logger.info("storage.copy src=%s dst=%s", safe_key_for_log(src_key), safe_key_for_log(dst_key))
    try:
        client.copy_object(
            Bucket=get_bucket(),
            CopySource={"Bucket": get_bucket(), "Key": src_key},
            Key=dst_key,
        )
    except Exception as exc:  # noqa: BLE001
        raise _translate(exc) from exc
