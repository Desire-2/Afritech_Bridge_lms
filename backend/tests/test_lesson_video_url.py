"""Route-level tests for GET /api/v1/lessons/<id>/video-url (Phase 4).

Covers:
- auth required (401)
- authorize-BEFORE-sign: enrolled student / owner instructor / admin get a
  signed URL; non-enrolled users never trigger presigning (403/404)
- TTL policy (storage.video_presign_ttl): duration+900 floor 1h, 4h default
  when unknown, 7-day cap
- no-video lessons -> 404 without signing
- StorageError from presigning -> clean JSON 5xx via the app-level handler

Storage.presign_get is mocked — no R2 calls. tests/conftest.py points the app
at an isolated temp SQLite before ``main`` is imported.

Helpers return plain ids (never ORM objects) because the session closes when
the app context exits.
"""
from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from flask_jwt_extended import create_access_token

from src.models.course_models import Course, Module, Lesson, Enrollment
from src.models.user_models import db, User, Role
from src.services.storage import StorageError

SIGNED_URL = "https://signed.example/lesson-video?X-Amz-Signature=test"


@pytest.fixture()
def app():
    from main import app as flask_app

    flask_app.config["TESTING"] = True
    with flask_app.app_context():
        # Idempotent: an earlier fixture (test_internship) drops all tables.
        db.create_all()
        for role_name in ("student", "instructor", "admin"):
            if not Role.query.filter_by(name=role_name).first():
                db.session.add(Role(name=role_name))
        db.session.commit()
        yield flask_app


def _make_user(app, role_name: str) -> int:
    suffix = uuid.uuid4().hex[:8]
    with app.app_context():
        role = Role.query.filter_by(name=role_name).first()
        user = User(
            username=f"{role_name}_{suffix}",
            email=f"{role_name}_{suffix}@test.local",
            password_hash="not-a-real-hash",
            role_id=role.id,
        )
        db.session.add(user)
        db.session.commit()
        return user.id  # plain int: session closes with this context


def _headers(app, user_id: int) -> dict:
    with app.app_context():
        token = create_access_token(identity=str(user_id))
    return {"Authorization": f"Bearer {token}"}


def _scene(app, *, published=True, duration=120.0, with_video=True):
    """Create instructor + course + module + lesson; return plain ids."""
    with app.app_context():
        instructor_id = _make_user(app, "instructor")
        course = Course(
            title=f"R2 video course {uuid.uuid4().hex[:8]}",
            description="video url test",
            instructor_id=instructor_id,
            is_published=published,
        )
        db.session.add(course)
        db.session.flush()
        module = Module(title="Module 1", course_id=course.id)
        db.session.add(module)
        db.session.flush()
        lesson = Lesson(
            title="Lesson 1",
            content_type="video",
            content_data="{}",
            module_id=module.id,
            video_key=(f"courses/{course.id}/lessons/{module.id}/video/abc.mp4"
                       if with_video else None),
            video_duration_seconds=duration,
        )
        db.session.add(lesson)
        db.session.commit()
        return instructor_id, course.id, lesson.id


def _enroll(app, student_id: int, course_id: int) -> None:
    with app.app_context():
        db.session.add(Enrollment(student_id=student_id, course_id=course_id))
        db.session.commit()


def _get(app, lesson_id: int, headers: dict | None):
    return app.test_client().get(
        f"/api/v1/lessons/{lesson_id}/video-url", headers=headers or {}
    )


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

def test_requires_auth(app):
    _instructor_id, _course_id, lesson_id = _scene(app)
    resp = _get(app, lesson_id, headers=None)
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Authorization (before signing)
# ---------------------------------------------------------------------------

def test_enrolled_student_gets_signed_url(app):
    _instructor_id, course_id, lesson_id = _scene(app, duration=120.0)
    student_id = _make_user(app, "student")
    _enroll(app, student_id, course_id)
    headers = _headers(app, student_id)

    with patch("src.services.storage.presign_get", return_value=SIGNED_URL) as sign:
        resp = _get(app, lesson_id, headers)

    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["url"] == SIGNED_URL
    assert body["expires_in"] == 3600  # max(120 + 900, 3600)
    assert body["expires_at"].endswith("Z")
    assert body["video_duration_seconds"] == 120.0
    assert "video_key" not in body  # internal key stays server-side
    sign.assert_called_once()
    signed_key = sign.call_args.args[0]
    assert signed_key.startswith(f"courses/{course_id}/lessons/")
    assert signed_key.endswith("/video/abc.mp4")
    assert sign.call_args.kwargs["expires_in"] == 3600


def test_not_enrolled_student_forbidden_before_signing(app):
    _instructor_id, _course_id, lesson_id = _scene(app)
    student_id = _make_user(app, "student")
    headers = _headers(app, student_id)

    with patch("src.services.storage.presign_get", return_value=SIGNED_URL) as sign:
        resp = _get(app, lesson_id, headers)

    assert resp.status_code == 403
    sign.assert_not_called()


def test_unpublished_course_hidden_from_students(app):
    _instructor_id, course_id, lesson_id = _scene(app, published=False)
    student_id = _make_user(app, "student")
    _enroll(app, student_id, course_id)
    headers = _headers(app, student_id)

    with patch("src.services.storage.presign_get", return_value=SIGNED_URL) as sign:
        resp = _get(app, lesson_id, headers)

    assert resp.status_code == 404  # existence hidden, mirrors get_lesson
    sign.assert_not_called()


def test_owner_instructor_allowed_even_if_unpublished(app):
    instructor_id, _course_id, lesson_id = _scene(app, published=False)
    headers = _headers(app, instructor_id)

    with patch("src.services.storage.presign_get", return_value=SIGNED_URL) as sign:
        resp = _get(app, lesson_id, headers)

    assert resp.status_code == 200
    assert resp.get_json()["url"] == SIGNED_URL
    sign.assert_called_once()


def test_admin_allowed_on_unpublished_course(app):
    _instructor_id, _course_id, lesson_id = _scene(app, published=False)
    admin_id = _make_user(app, "admin")
    headers = _headers(app, admin_id)

    with patch("src.services.storage.presign_get", return_value=SIGNED_URL) as sign:
        resp = _get(app, lesson_id, headers)

    assert resp.status_code == 200
    sign.assert_called_once()


def test_other_instructor_without_enrollment_forbidden(app):
    """A different (non-owner) instructor needs an enrollment like anyone else."""
    _instructor_id, _course_id, lesson_id = _scene(app, published=True)
    other_id = _make_user(app, "instructor")
    headers = _headers(app, other_id)

    with patch("src.services.storage.presign_get", return_value=SIGNED_URL) as sign:
        resp = _get(app, lesson_id, headers)

    assert resp.status_code == 403
    sign.assert_not_called()


def test_lesson_without_video_404(app):
    instructor_id, _course_id, lesson_id = _scene(app, with_video=False)
    headers = _headers(app, instructor_id)

    with patch("src.services.storage.presign_get", return_value=SIGNED_URL) as sign:
        resp = _get(app, lesson_id, headers)

    assert resp.status_code == 404
    sign.assert_not_called()


# ---------------------------------------------------------------------------
# TTL policy (storage.video_presign_ttl)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "duration,expected",
    [
        (120.0, 3600),       # short video -> 1h floor
        (7200.0, 8100),      # duration + 900s grace
        (None, 14400),       # unknown -> 4h default
        (900000.0, 604800),  # capped at the 7-day presign limit
    ],
)
def test_ttl_policy(app, duration, expected):
    instructor_id, _course_id, lesson_id = _scene(app, duration=duration)
    headers = _headers(app, instructor_id)

    with patch("src.services.storage.presign_get", return_value=SIGNED_URL) as sign:
        resp = _get(app, lesson_id, headers)

    assert resp.status_code == 200
    assert resp.get_json()["expires_in"] == expected
    assert sign.call_args.kwargs["expires_in"] == expected


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------

def test_storage_error_returns_clean_5xx(app):
    instructor_id, _course_id, lesson_id = _scene(app)
    headers = _headers(app, instructor_id)

    with patch("src.services.storage.presign_get", side_effect=StorageError()):
        resp = _get(app, lesson_id, headers)

    assert resp.status_code == 503
    body = resp.get_json()
    assert body["message"] == "Storage operation failed"
