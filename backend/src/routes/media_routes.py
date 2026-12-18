"""
Media upload endpoints (R2).

  POST /api/v1/media/upload           server-side upload (small files, <=10 MB)
  POST /api/v1/media/presign-upload   presigned PUT for direct browser upload
  POST /api/v1/media/confirm-upload   verify an object landed before the DB
                                      is updated for it

Authorization happens BEFORE any URL is signed — a presigned URL is a bearer
token. Instructors/admins may upload to courses they own; enrolled students
may upload for the `submission` purpose; any authenticated user may upload an
`avatar` for themselves.

Object keys are returned to the client and submitted back on the course/
lesson create/update calls. Presigned URLs are never stored anywhere.
"""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required, get_jwt_identity

from ..models.user_models import db, User
from ..models.course_models import Course, Module, Lesson, Enrollment
from ..services import storage
from ..services.storage import StorageError
from ..utils.media_validation import (
    MediaValidationError,
    PURPOSE_KIND,
    PURPOSE_RULES,
    validate_content_type,
    validate_size,
)
from ..utils.media_upload import (
    parse_request_body,
    store_uploaded_file,
)

logger = logging.getLogger(__name__)

media_bp = Blueprint("media_bp", __name__, url_prefix="/api/v1/media")

# Direct (browser -> R2) uploads above this size must use presign-upload;
# at or below it we accept a plain backend POST.
BACKEND_UPLOAD_MAX_BYTES = 10 * 1024 * 1024  # 10 MB

# Presigned PUT lifetime. PUTs are short-lived by design: the client uses the
# URL immediately and then confirms the upload.
PRESIGN_PUT_EXPIRES = 900  # 15 minutes


# ---------------------------------------------------------------------------
# Authorization helpers
# ---------------------------------------------------------------------------


def _current_user():
    identity = get_jwt_identity()
    try:
        uid = int(identity)
    except (TypeError, ValueError):
        return None
    return User.query.get(uid)


def _is_admin(user) -> bool:
    return bool(user and user.role and user.role.name == "admin")


def _is_instructor(user) -> bool:
    return bool(user and user.role and user.role.name in ("instructor", "admin"))


def _authorize_lesson_context(user, course_id, lesson_id=None):
    """Validate that course/lesson exist and are consistent, and that the
    caller may write media for them. Returns (course, lesson) or raises
    MediaValidationError with an attached status code."""
    course = Course.query.get(course_id) if course_id else None
    if not course:
        raise MediaValidationError("Course not found", status=404)

    lesson = None
    if lesson_id:
        lesson = Lesson.query.get(lesson_id)
        if not lesson:
            raise MediaValidationError("Lesson not found", status=404)
        module = Module.query.get(lesson.module_id)
        if not module or module.course_id != course.id:
            raise MediaValidationError("Lesson does not belong to this course", status=400)

    if _is_admin(user):
        return course, lesson
    if _is_instructor(user):
        if course.instructor_id != user.id:
            raise MediaValidationError("Access denied to this course", status=403)
        return course, lesson

    # students: only the submission purpose, and only when enrolled
    enrollment = Enrollment.query.filter_by(
        student_id=user.id, course_id=course.id
    ).first()
    if not enrollment:
        raise MediaValidationError("Not enrolled in this course", status=403)
    return course, lesson


def authorize_purpose(purpose, user, course_id=None, lesson_id=None):
    """Full authorization for a media purpose. Raises on failure."""
    from ..utils.media_validation import validate_purpose

    validate_purpose(purpose)

    if purpose == "avatar":
        return  # own avatar only — enforced by callers via user_id

    if purpose == "submission":
        if not course_id:
            raise MediaValidationError("course_id is required", status=400)
        _authorize_lesson_context(user, course_id, lesson_id)
        return

    # cover / video / thumbnail / resource -> instructor/admin of the course
    if not _is_instructor(user):
        raise MediaValidationError("Instructor access required", status=403)
    if not course_id:
        raise MediaValidationError("course_id is required", status=400)
    _authorize_lesson_context(user, course_id, lesson_id)


# ---------------------------------------------------------------------------
# POST /api/v1/media/upload — server-side upload for small files
# ---------------------------------------------------------------------------


@media_bp.route("/upload", methods=["POST"])
@jwt_required()
def upload_file():
    try:
        user = _current_user()
        if not user:
            return jsonify({"message": "Authentication required"}), 401

        purpose = request.form.get("purpose") or (request.form.to_dict() or {}).get("purpose")
        if not purpose:
            return jsonify({"message": "purpose is required"}), 400

        course_id = _to_int(request.form.get("course_id"))
        lesson_id = _to_int(request.form.get("lesson_id"))

        authorize_purpose(purpose, user, course_id, lesson_id)

        file_storage = request.files.get("file")
        if file_storage is None:
            return jsonify({"message": "file is required"}), 400

        # Oversized files must go through presign-upload (direct PUT).
        size_hint = _file_length(file_storage)
        if size_hint is not None and size_hint > BACKEND_UPLOAD_MAX_BYTES:
            return jsonify({
                "message": "File exceeds the backend upload limit; use presign-upload"
            }), 413

        user_id = user.id if purpose == "avatar" else None
        key, meta = store_uploaded_file(
            purpose,
            file_storage,
            course_id=course_id,
            lesson_id=lesson_id,
            user_id=user_id,
        )
        return jsonify({"message": "Uploaded", "key": key, **meta}), 201

    except MediaValidationError as exc:
        return jsonify({"message": str(exc)}), exc.status
    except StorageError:
        # handled by the app-level StorageError handler; re-raise so the
        # clean JSON 5xx response is produced there.
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error("media.upload_failed error=%s", type(exc).__name__)
        return jsonify({"message": "Upload failed"}), 500


# ---------------------------------------------------------------------------
# POST /api/v1/media/presign-upload — direct browser upload
# ---------------------------------------------------------------------------


@media_bp.route("/presign-upload", methods=["POST"])
@jwt_required()
def presign_upload():
    try:
        user = _current_user()
        if not user:
            return jsonify({"message": "Authentication required"}), 401

        data, _ = parse_request_body()
        purpose = data.get("purpose")
        if not purpose:
            return jsonify({"message": "purpose is required"}), 400

        filename = data.get("filename")
        content_type = data.get("content_type")
        size = data.get("size")
        course_id = data.get("course_id")
        lesson_id = data.get("lesson_id")

        # 1) authorize BEFORE signing anything
        authorize_purpose(purpose, user, course_id, lesson_id)

        # 2) validate declared type and size against the purpose allowlists
        ct = validate_content_type(purpose, content_type)
        sz = validate_size(purpose, size)
        if sz > BACKEND_UPLOAD_MAX_BYTES:
            # fine — that's exactly what presign is for; no extra check
            pass

        # 3) build the server-side key (UUID filename, validated extension)
        from ..utils.media_validation import extension_for

        ext = extension_for(ct) or _ext_from_filename(filename, purpose)
        kind = PURPOSE_KIND[purpose]
        user_id = user.id if purpose == "avatar" else None
        key = storage.make_key(
            kind,
            course_id=course_id or 0,
            lesson_id=lesson_id,
            user_id=user_id,
            media_type="image" if ct.startswith("image/") else ("video" if ct.startswith("video/") else "document"),
            filename=filename,
            ext=ext,
        )

        # 4) sign the PUT with ContentType baked into the signature
        upload_url = storage.presign_put(key, ct, expires_in=PRESIGN_PUT_EXPIRES)

        return jsonify({
            "key": key,
            "upload_url": upload_url,
            "expires_in": PRESIGN_PUT_EXPIRES,
            "content_type": ct,
            "size": sz,
        }), 200

    except MediaValidationError as exc:
        return jsonify({"message": str(exc)}), exc.status
    except StorageError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error("media.presign_failed error=%s", type(exc).__name__)
        return jsonify({"message": "Could not create upload URL"}), 500


# ---------------------------------------------------------------------------
# POST /api/v1/media/confirm-upload — verify the object actually landed
# ---------------------------------------------------------------------------


@media_bp.route("/confirm-upload", methods=["POST"])
@jwt_required()
def confirm_upload():
    try:
        user = _current_user()
        if not user:
            return jsonify({"message": "Authentication required"}), 401

        data, _ = parse_request_body()
        purpose = data.get("purpose")
        key = data.get("key")
        course_id = data.get("course_id")
        lesson_id = data.get("lesson_id")
        filename = data.get("filename") or "file"

        if not purpose or not key:
            return jsonify({"message": "purpose and key are required"}), 400

        # Authorization again: the key must belong to this purpose's namespace
        authorize_purpose(purpose, user, course_id, lesson_id)
        _assert_key_matches_purpose(key, purpose, course_id, lesson_id, user)

        info = storage.head(key)
        if info is None:
            return jsonify({"message": "Uploaded object not found"}), 404

        return jsonify({
            "key": key,
            "filename": filename,
            "size": info["size"],
            "content_type": info["content_type"],
            "etag": info["etag"],
        }), 200

    except MediaValidationError as exc:
        return jsonify({"message": str(exc)}), exc.status
    except StorageError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.error("media.confirm_failed error=%s", type(exc).__name__)
        return jsonify({"message": "Confirm failed"}), 500


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _to_int(value):
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _file_length(file_storage):
    try:
        stream = file_storage.stream
        pos = stream.tell()
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(pos)
        return size
    except (AttributeError, OSError, ValueError):
        return None


def _ext_from_filename(filename, purpose):
    from ..utils.media_validation import PURPOSE_RULES as _rules
    from ..services.storage import sanitize_extension

    media_type = "image" if "image" in purpose or purpose in ("cover", "thumbnail", "avatar") else (
        "video" if purpose == "video" else "document"
    )
    return sanitize_extension(filename, media_type)


def _assert_key_matches_purpose(key, purpose, course_id, lesson_id, user):
    """Reject attempts to confirm (and thereby bind) keys outside the
    namespace the caller is authorized for."""
    try:
        storage.validate_key(key)
    except StorageError:
        raise MediaValidationError("Invalid key", status=400) from None

    kind = PURPOSE_KIND.get(purpose)
    expected_prefixes = []
    if kind == "cover":
        expected_prefixes.append(f"courses/{course_id}/cover/")
    elif kind == "lesson_video":
        expected_prefixes.append(f"courses/{course_id}/lessons/{lesson_id}/video/")
    elif kind == "lesson_thumbnail":
        expected_prefixes.append(f"courses/{course_id}/lessons/{lesson_id}/thumbnail/")
    elif kind == "lesson_resource":
        expected_prefixes.append(f"courses/{course_id}/lessons/{lesson_id}/resources/")
    elif kind == "submission":
        expected_prefixes.append(f"submissions/{course_id}/{user.id}/")
    elif kind == "avatar":
        expected_prefixes.append(f"avatars/{user.id}/")

    if not any(key.startswith(p) for p in expected_prefixes):
        raise MediaValidationError("Key does not match the requested purpose", status=403)
