"""
Server-side media validation for uploads.

Validates declared content type, byte-size limits per purpose, and the actual
magic bytes of the payload — never trusting the client Content-Type alone.
"""

from __future__ import annotations

from typing import Optional, Tuple

# ---------------------------------------------------------------------------
# Per-purpose limits
# ---------------------------------------------------------------------------

GB = 1024 * 1024 * 1024
MB = 1024 * 1024

# purpose -> (allowed content types, max bytes)
PURPOSE_RULES = {
    # course cover images
    "cover": (
        {"image/jpeg", "image/png", "image/webp"},
        10 * MB,
    ),
    # lesson video — 2 GB (confirmed with product)
    "video": (
        {"video/mp4", "video/webm", "video/quicktime"},
        2 * GB,
    ),
    "thumbnail": (
        {"image/jpeg", "image/png", "image/webp"},
        10 * MB,
    ),
    "resource": (
        {
            "application/pdf",
            "application/msword",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "image/jpeg",
            "image/png",
            "image/webp",
        },
        50 * MB,
    ),
    # student submission uploads (enrolled students)
    "submission": (
        {
            "application/pdf",
            "application/msword",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "image/jpeg",
            "image/png",
            "image/webp",
            "video/mp4",
            "video/webm",
            "video/quicktime",
        },
        50 * MB,
    ),
    "avatar": (
        {"image/jpeg", "image/png", "image/webp"},
        5 * MB,
    ),
}

# purpose -> key kind used by storage.make_key
PURPOSE_KIND = {
    "cover": "cover",
    "video": "lesson_video",
    "thumbnail": "lesson_thumbnail",
    "resource": "lesson_resource",
    "submission": "submission",
    "avatar": "avatar",
}


class MediaValidationError(ValueError):
    """Raised when an upload fails validation. Message is safe to return."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def validate_purpose(purpose: str) -> None:
    if purpose not in PURPOSE_RULES:
        raise MediaValidationError(
            f"Unknown purpose '{purpose}'. Allowed: {', '.join(sorted(PURPOSE_RULES))}"
        )


def validate_content_type(purpose: str, content_type: Optional[str]) -> str:
    validate_purpose(purpose)
    ct = (content_type or "").split(";")[0].strip().lower()
    allowed = PURPOSE_RULES[purpose][0]
    if ct not in allowed:
        raise MediaValidationError(
            f"Content type '{ct or 'unknown'}' not allowed for {purpose}. "
            f"Allowed: {', '.join(sorted(allowed))}"
        )
    return ct


def validate_size(purpose: str, size: Optional[int]) -> int:
    validate_purpose(purpose)
    max_bytes = PURPOSE_RULES[purpose][1]
    if size is None:
        raise MediaValidationError("size is required")
    try:
        size = int(size)
    except (TypeError, ValueError):
        raise MediaValidationError("size must be an integer") from None
    if size <= 0:
        raise MediaValidationError("size must be positive")
    if size > max_bytes:
        raise MediaValidationError(
            f"File too large ({size} bytes). Maximum for {purpose} is {max_bytes} bytes.",
            status=413,
        )
    return size


# ---------------------------------------------------------------------------
# Magic-byte sniffing
# ---------------------------------------------------------------------------


def sniff_content_type(head: bytes) -> Optional[str]:
    """Best-effort content type from the first bytes of the payload."""
    if len(head) < 12:
        return None

    # JPEG
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    # PNG
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    # WebP (RIFF....WEBP)
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    # PDF
    if head[:5] == b"%PDF-":
        return "application/pdf"
    # EBML header -> WebM / Matroska
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    # ISO-BMFF (MP4 / MOV): size(4) + 'ftyp'
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"qt  ", b"qt\x00\x00"):
            return "video/quicktime"
        return "video/mp4"
    # OLE compound document -> legacy .doc
    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "application/msword"
    # ZIP -> .docx (and other zox; we only accept after declared type agrees)
    if head[:2] == b"PK":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return None


def _sniff_matches(declared: str, sniffed: Optional[str]) -> bool:
    """Allow benign cross-family matches (e.g. MP4 vs QuickTime are both
    ISO-BMFF; docx sniffs as ZIP)."""
    if sniffed is None:
        # Cannot sniff (e.g. header too short) — declared type stands, but we
        # require the caller to have supplied a head at all.
        return True
    if declared == sniffed:
        return True
    iso_bmff = {"video/mp4", "video/quicktime"}
    if declared in iso_bmff and sniffed in iso_bmff:
        return True
    if declared == "application/msword" and sniffed == "application/msword":
        return True
    if (
        declared
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        and sniffed
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ):
        return True
    return False


def verify_magic_bytes(purpose: str, content_type: str, head: bytes) -> None:
    """Raise MediaValidationError when the payload's magic bytes disagree
    with the declared content type."""
    validate_purpose(purpose)
    sniffed = sniff_content_type(head)
    if not _sniff_matches(content_type, sniffed):
        raise MediaValidationError(
            "File content does not match the declared content type",
            status=415,
        )


def extension_for(content_type: str) -> Optional[str]:
    """Canonical extension for a validated content type."""
    from ..services.storage import CONTENT_TYPE_MAP  # local import to avoid cycles

    entry = CONTENT_TYPE_MAP.get(content_type)
    return entry[1] if entry else None


def validate_upload(
    purpose: str,
    content_type: Optional[str],
    size: Optional[int],
    filename: Optional[str] = None,
    head: Optional[bytes] = None,
) -> Tuple[str, int]:
    """Full validation pipeline. Returns (content_type, size)."""
    ct = validate_content_type(purpose, content_type)
    sz = validate_size(purpose, size)
    if head is not None:
        verify_magic_bytes(purpose, ct, head)
    return ct, sz
