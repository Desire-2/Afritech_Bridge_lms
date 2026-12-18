"""
Shared helpers for storing uploaded media files in R2.

Used by the media blueprint (src/routes/media_routes.py) and by the
course/lesson create/update endpoints when they receive multipart bodies.

Ground rules enforced here:
  * the object key is always generated server-side (UUID filename),
  * content type is verified against magic bytes, never trusted from the
    client alone,
  * size limits are enforced per purpose,
  * callers get back (key, metadata) and are responsible for compensating
    deletes if their DB write fails (see delete_keys_safely).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

from ..services import storage
from ..services.storage import StorageError
from ..utils.media_validation import (
    MediaValidationError,
    PURPOSE_KIND,
    extension_for,
    validate_upload,
)

logger = logging.getLogger(__name__)

# How many leading bytes we sniff for magic-byte verification.
SNIFF_BYTES = 64


def delete_keys_safely(keys) -> None:
    """Best-effort compensating delete (orphan safety). Never raises —
    objects we fail to clean up are logged at warning level so they can be
    picked up by scripts/r2_orphan_scan.py."""
    for key in keys:
        if not key:
            continue
        try:
            storage.delete(key)
        except StorageError as exc:
            logger.warning(
                "orphan_cleanup_failed key=%s reason=%s",
                storage.safe_key_for_log(key),
                exc,
            )


def store_uploaded_file(
    purpose: str,
    file_storage,
    *,
    course_id: Optional[int] = None,
    lesson_id: Optional[int] = None,
    user_id: Optional[int] = None,
    filename: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Validate and stream an uploaded file (werkzeug FileStorage) to R2.

    Returns (key, {filename, size, content_type}).

    Raises MediaValidationError (400/413/415) or StorageError (5xx).
    """
    if file_storage is None or not getattr(file_storage, "filename", None):
        raise MediaValidationError("No file provided")

    client_name = filename or file_storage.filename
    declared = (file_storage.mimetype or "").split(";")[0].strip().lower()

    # Read only the leading bytes for sniffing; the rest streams.
    stream = file_storage.stream
    head = stream.read(SNIFF_BYTES)
    if isinstance(head, str):  # pragma: no cover - defensive
        head = head.encode("utf-8", "ignore")
    try:
        stream.seek(0)
    except (AttributeError, OSError):
        pass

    size = _file_size(file_storage, head)
    content_type, size = validate_upload(purpose, declared, size, client_name, head)

    kind = PURPOSE_KIND[purpose]
    ext = extension_for(content_type)
    key = storage.make_key(
        kind,
        course_id=course_id or 0,
        lesson_id=lesson_id,
        user_id=user_id,
        media_type=_media_type_for(purpose, content_type),
        filename=client_name,
        ext=ext,
    )

    storage.upload_fileobj(stream, key, content_type)
    return key, {
        "filename": client_name,
        "size": size,
        "content_type": content_type,
    }


def store_uploaded_bytes(
    purpose: str,
    data: bytes,
    *,
    declared_content_type: Optional[str],
    filename: Optional[str],
    course_id: Optional[int] = None,
    lesson_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Same as store_uploaded_file but for an in-memory payload (small files)."""
    from ..utils.media_validation import validate_upload as _vu

    head = data[:SNIFF_BYTES]
    content_type, size = _vu(purpose, declared_content_type, len(data), filename, head)
    kind = PURPOSE_KIND[purpose]
    ext = extension_for(content_type)
    key = storage.make_key(
        kind,
        course_id=course_id or 0,
        lesson_id=lesson_id,
        user_id=user_id,
        media_type=_media_type_for(purpose, content_type),
        filename=filename,
        ext=ext,
    )
    storage.upload_bytes(data, key, content_type)
    return key, {"filename": filename or "upload", "size": size, "content_type": content_type}


def _media_type_for(purpose: str, content_type: str) -> str:
    if content_type.startswith("image/"):
        return "image"
    if content_type.startswith("video/"):
        return "video"
    return "document"


def _file_size(file_storage, head: bytes) -> int:
    """Best-effort size of an uploaded file without loading it fully."""
    stream = getattr(file_storage, "stream", None)
    if stream is None:
        return len(head)
    try:
        pos = stream.tell()
        stream.seek(0, 2)  # SEEK_END
        size = stream.tell()
        stream.seek(pos)
        return size
    except (AttributeError, OSError, ValueError):
        return len(head)


# ---------------------------------------------------------------------------
# Request-body helpers (multipart vs JSON)
# ---------------------------------------------------------------------------

_BOOL_FIELDS = {
    "is_published",
    "auto_saved",
    "video_completed",
    "is_released",
    "collaboration_allowed",
}
_INT_FIELDS = {
    "order",
    "duration_minutes",
    "instructor_id",
    "course_id",
    "module_id",
    "lesson_id",
    "max_file_size_mb",
    "max_team_size",
    "price",
    "module_release_count",
    "module_release_interval_days",
}
_FLOAT_FIELDS = {"progress", "video_duration_seconds"}


def coerce_form_values(form) -> Dict[str, Any]:
    """Convert werkzeug ImmutableMultiForm values into JSON-ish types so the
    existing JSON handlers can consume multipart bodies unchanged."""
    data: Dict[str, Any] = {}
    for key in form.keys():
        value = form.get(key)
        if value is None:
            continue
        if key in _BOOL_FIELDS:
            data[key] = str(value).strip().lower() in ("1", "true", "yes", "on")
        elif key in _INT_FIELDS:
            try:
                data[key] = int(value)
            except (TypeError, ValueError):
                data[key] = value  # let existing validators report it
        elif key in _FLOAT_FIELDS:
            try:
                data[key] = float(value)
            except (TypeError, ValueError):
                data[key] = value
        else:
            data[key] = value
    return data


def parse_request_body(silent: bool = False) -> Tuple[Dict[str, Any], bool]:
    """Return (data, is_multipart).

    JSON bodies are passed through untouched (additive: the existing flow
    keeps working byte-for-byte). Multipart bodies are coerced into the same
    shape. `silent=True` tolerates a missing/invalid JSON body (returns {})
    instead of raising a 415 — used by the media endpoints.
    """
    if request_is_multipart():
        return coerce_form_values(_form()), True
    data = _request_get_json(silent=silent)
    return (data if data else {}), False


def request_is_multipart() -> bool:
    from flask import request

    # content_type is None on bodyless requests (GET) — treat as not multipart
    return bool(request.files) or (request.content_type or "").startswith("multipart/form-data")


def _form():
    from flask import request

    return request.form


def _request_get_json(silent: bool = False):
    from flask import request

    return request.get_json(silent=silent) or {}
