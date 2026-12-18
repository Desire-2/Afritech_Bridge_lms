"""Route-level integration tests for multipart course creation (Phase 3).

Covers the legacy ``POST /api/v1/courses`` flow with an attached cover image:
- key scheme stored in DB and returned (object key, never a presigned URL)
- magic-byte mismatch rejected with no course row left behind (rollback)
- plain JSON create (the pre-existing, non-multipart path) still works
- auth still enforced

Storage is mocked at the ``src.services.storage`` layer, so no R2 calls happen.
tests/conftest.py forces DATABASE_URL to :memory: before ``main`` is imported,
so this file can safely import the real app.
"""
from __future__ import annotations

import io
import uuid
from unittest.mock import patch

import pytest
from flask_jwt_extended import create_access_token

from src.models.course_models import Course
from src.models.user_models import db, User, Role

# >= 12 bytes so sniffing actually runs (short heads fall back to declared type)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"


@pytest.fixture()
def app():
    from main import app as flask_app

    flask_app.config["TESTING"] = True
    with flask_app.app_context():
        # Idempotent: protects this file if an earlier fixture dropped tables.
        db.create_all()
        if not Role.query.filter_by(name="instructor").first():
            db.session.add(Role(name="instructor"))
            db.session.commit()
        yield flask_app


@pytest.fixture()
def auth_headers(app):
    """JWT headers for a freshly created instructor."""
    with app.app_context():
        role = Role.query.filter_by(name="instructor").first()
        suffix = uuid.uuid4().hex[:10]
        user = User(
            username=f"tutor_{suffix}",
            email=f"tutor_{suffix}@test.local",
            password_hash="not-a-real-hash",
            role_id=role.id,
        )
        db.session.add(user)
        db.session.commit()
        token = create_access_token(identity=str(user.id))
    return {"Authorization": f"Bearer {token}"}


def _unique_title() -> str:
    return f"R2 multipart course {uuid.uuid4().hex[:8]}"


def test_multipart_create_with_cover_image(app, auth_headers):
    title = _unique_title()
    with patch("src.services.storage.upload_fileobj") as upload_mock, patch(
        "src.services.storage.delete"
    ) as delete_mock:
        resp = app.test_client().post(
            "/api/v1/courses",
            data={
                "title": title,
                "description": "cover upload integration test",
                "cover_image": (io.BytesIO(PNG), "cover.png"),
            },
            content_type="multipart/form-data",
            headers=auth_headers,
        )

    assert resp.status_code == 201, resp.get_json()
    body = resp.get_json()

    # Object key (never a URL) in the response, correct scheme
    key = body["cover_image_key"]
    assert key
    assert not key.startswith("http")
    assert key.startswith(f"courses/{body['id']}/cover/")
    assert key.endswith(".png")

    # Same key persisted on the row
    with app.app_context():
        course = db.session.get(Course, body["id"])
        assert course is not None
        assert course.cover_image_key == key

    # Uploaded exactly once with the validated content type
    assert upload_mock.call_count == 1
    _stream, uploaded_key, content_type = upload_mock.call_args[0]
    assert uploaded_key == key
    assert content_type == "image/png"
    # Nothing to clean up on the happy path
    delete_mock.assert_not_called()

    # No presigned URL material anywhere in the response body
    raw = resp.get_data(as_text=True)
    assert "X-Amz" not in raw
    assert "r2.cloudflarestorage" not in raw


def test_multipart_create_rejects_mismatched_content(app, auth_headers):
    """PDF bytes declared as .png -> 415, no course row, no upload."""
    title = _unique_title()
    with patch("src.services.storage.upload_fileobj") as upload_mock, patch(
        "src.services.storage.delete"
    ):
        resp = app.test_client().post(
            "/api/v1/courses",
            data={
                "title": title,
                "description": "content mismatch test",
                "cover_image": (io.BytesIO(PDF), "cover.png"),
            },
            content_type="multipart/form-data",
            headers=auth_headers,
        )

    assert resp.status_code == 415, resp.get_json()
    upload_mock.assert_not_called()

    # The flushed course row must have been rolled back
    with app.app_context():
        assert Course.query.filter_by(title=title).first() is None


def test_json_create_without_file_still_works(app, auth_headers):
    """Pre-existing non-multipart path unchanged: 201, no key, no storage call."""
    title = _unique_title()
    with patch("src.services.storage.upload_fileobj") as upload_mock:
        resp = app.test_client().post(
            "/api/v1/courses",
            json={"title": title, "description": "plain json create"},
            headers=auth_headers,
        )

    assert resp.status_code == 201, resp.get_json()
    body = resp.get_json()
    assert body["cover_image_key"] is None
    upload_mock.assert_not_called()


def test_create_requires_auth(app):
    resp = app.test_client().post(
        "/api/v1/courses",
        json={"title": _unique_title(), "description": "no token"},
    )
    assert resp.status_code == 401
