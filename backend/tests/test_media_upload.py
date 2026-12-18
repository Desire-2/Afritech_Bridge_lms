"""
Phase 3 tests: media upload helpers + media endpoints.

Covers:
  * multipart/JSON body parsing (JSON flow must be untouched),
  * server-side upload validation (magic bytes, size, key scheme),
  * orphan-safety compensating deletes (never raise),
  * authorize-BEFORE-sign ordering on presign-upload,
  * key-namespace enforcement on confirm-upload,
  * backend 10 MB limit -> 413 directing clients to presign.

No conftest.py exists in this repo, so every fixture is local to this file.
Storage and DB access are mocked — these run without R2 credentials or a DB.
"""

from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from werkzeug.datastructures import FileStorage, MultiDict

from src.services import storage
from src.services.storage import StorageError
from src.utils import media_upload
from src.utils.media_upload import (
    coerce_form_values,
    delete_keys_safely,
    parse_request_body,
    store_uploaded_bytes,
    store_uploaded_file,
)
from src.utils.media_validation import MediaValidationError

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 128
PDF_BYTES = b"%PDF-1.4\n" + b"\x00" * 128


def _file(data: bytes, name: str, content_type: str) -> FileStorage:
    return FileStorage(stream=io.BytesIO(data), filename=name, content_type=content_type)


# ---------------------------------------------------------------------------
# Body parsing (JSON untouched, multipart coerced)
# ---------------------------------------------------------------------------


def test_parse_request_body_json_untouched():
    app = Flask(__name__)
    with app.test_request_context("/x", json={"title": "T", "order": 3}):
        data, is_multipart = parse_request_body()
    assert is_multipart is False
    assert data == {"title": "T", "order": 3}  # no coercion applied to JSON


def test_parse_request_body_multipart_coerced():
    app = Flask(__name__)
    form = MultiDict([("title", "T"), ("is_published", "true"), ("order", "2")])
    with app.test_request_context(
        "/x", method="POST", data=form, content_type="multipart/form-data"
    ):
        data, is_multipart = parse_request_body()
    assert is_multipart is True
    assert data["title"] == "T"
    assert data["is_published"] is True  # bool field coerced
    assert data["order"] == 2  # int field coerced


def test_parse_request_body_missing_json_returns_empty():
    app = Flask(__name__)
    with app.test_request_context("/x", method="GET"):
        data, is_multipart = parse_request_body(silent=True)
    assert data == {} and is_multipart is False


def test_coerce_form_values_bad_int_left_for_validator():
    assert coerce_form_values(MultiDict([("order", "abc")]))["order"] == "abc"


# ---------------------------------------------------------------------------
# store_uploaded_file / store_uploaded_bytes
# ---------------------------------------------------------------------------


def test_store_uploaded_file_cover_key_scheme(monkeypatch):
    captured = {}

    def fake_upload(stream, key, content_type):
        captured.update(key=key, content_type=content_type)

    monkeypatch.setattr(storage, "upload_fileobj", fake_upload)

    key, meta = store_uploaded_file(
        "cover", _file(PNG_BYTES, "photo.png", "image/png"), course_id=7
    )
    assert key.startswith("courses/7/cover/") and key.endswith(".png")
    assert captured["content_type"] == "image/png"
    assert meta["content_type"] == "image/png"
    # filename is a server-side UUID, never the client filename
    uuid_part = key.split("/")[-1].rsplit(".", 1)[0]
    assert uuid_part != "photo" and len(uuid_part) >= 32


def test_store_uploaded_file_magic_byte_mismatch(monkeypatch):
    uploads = []
    monkeypatch.setattr(storage, "upload_fileobj", lambda *a: uploads.append(a))
    with pytest.raises(MediaValidationError) as exc:
        store_uploaded_file(
            "cover", _file(JPEG_BYTES, "fake.png", "image/png"), course_id=7
        )
    assert exc.value.status == 415
    assert uploads == []  # nothing was stored


def test_store_uploaded_file_no_filename(monkeypatch):
    with pytest.raises(MediaValidationError):
        store_uploaded_file("cover", _file(PNG_BYTES, "", "image/png"), course_id=7)


def test_store_uploaded_bytes_rejects_oversize_avatar():
    oversized = JPEG_BYTES + b"\x00" * (5 * 1024 * 1024)  # > 5 MB avatar limit
    with pytest.raises(MediaValidationError) as exc:
        store_uploaded_bytes(
            "avatar", oversized, declared_content_type="image/jpeg", filename="a.jpg"
        )
    assert exc.value.status == 413


def test_store_uploaded_bytes_rejects_unknown_purpose():
    with pytest.raises(MediaValidationError):
        store_uploaded_bytes(
            "evil", PDF_BYTES, declared_content_type="application/pdf", filename="a.pdf"
        )


def test_store_uploaded_bytes_resource_key_scheme(monkeypatch):
    monkeypatch.setattr(storage, "upload_bytes", lambda *a: None)
    key, meta = store_uploaded_bytes(
        "resource",
        PDF_BYTES,
        declared_content_type="application/pdf",
        filename="slides.pdf",
        course_id=3,
        lesson_id=9,
    )
    assert key.startswith("courses/3/lessons/9/resources/") and key.endswith(".pdf")
    assert meta["content_type"] == "application/pdf"


# ---------------------------------------------------------------------------
# Orphan safety
# ---------------------------------------------------------------------------


def test_delete_keys_safely_never_raises(monkeypatch, caplog):
    def boom(key):
        raise StorageError("r2 down")

    monkeypatch.setattr(storage, "delete", boom)
    with caplog.at_level("WARNING"):
        delete_keys_safely([None, "", "courses/1/cover/a.png"])  # must not raise
    assert any("orphan_cleanup_failed" in r.message for r in caplog.records)


def test_delete_keys_safely_calls_delete_for_each_key(monkeypatch):
    deleted = []
    monkeypatch.setattr(storage, "delete", deleted.append)
    delete_keys_safely(["a", "b"])
    assert deleted == ["a", "b"]


# ---------------------------------------------------------------------------
# Media endpoints: authorize BEFORE signing
# ---------------------------------------------------------------------------


@pytest.fixture()
def media_app(monkeypatch):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test"
    app.config["JWT_SECRET_KEY"] = "test-jwt"
    JWTManager(app)

    from src.routes import media_routes

    # DB access is out of scope for these tests: patch the context check but
    # keep authorize_purpose's own role logic real.
    monkeypatch.setattr(
        media_routes,
        "_authorize_lesson_context",
        lambda user, course_id, lesson_id=None: (SimpleNamespace(id=course_id), None),
    )
    app.register_blueprint(media_routes.media_bp)
    app.extensions["media_routes"] = media_routes
    return app


def _token(app, identity="1"):
    with app.test_request_context("/"):
        return create_access_token(identity=identity)


def _user(role="instructor", uid=1):
    return SimpleNamespace(id=uid, role=SimpleNamespace(name=role))


def test_presign_requires_auth(media_app):
    client = media_app.test_client()
    res = client.post("/api/v1/media/presign-upload", json={"purpose": "cover"})
    assert res.status_code in (401, 402, 422)


def test_presign_student_cover_denied_before_signing(media_app, monkeypatch):
    """A student must be rejected BEFORE any presigned URL is created."""
    from src.routes import media_routes

    signed = []
    monkeypatch.setattr(
        media_routes.storage, "presign_put", lambda *a, **k: signed.append(a)
    )
    monkeypatch.setattr(media_routes, "_current_user", lambda: _user("student", 5))

    client = media_app.test_client()
    res = client.post(
        "/api/v1/media/presign-upload",
        json={"purpose": "cover", "course_id": 1, "filename": "a.png",
              "content_type": "image/png", "size": 100},
        headers={"Authorization": f"Bearer {_token(media_app)}"},
    )
    assert res.status_code == 403
    assert signed == []  # nothing was signed


def test_presign_instructor_cover_success(media_app, monkeypatch):
    from src.routes import media_routes

    calls = {}

    def fake_presign(key, content_type, expires_in=None):
        calls.update(key=key, content_type=content_type, expires_in=expires_in)
        return "https://r2.example/presigned-put"

    monkeypatch.setattr(media_routes.storage, "presign_put", fake_presign)
    monkeypatch.setattr(media_routes, "_current_user", lambda: _user("instructor", 1))

    client = media_app.test_client()
    res = client.post(
        "/api/v1/media/presign-upload",
        json={"purpose": "cover", "course_id": 1, "filename": "a.png",
              "content_type": "image/png", "size": 5000},
        headers={"Authorization": f"Bearer {_token(media_app)}"},
    )
    assert res.status_code == 200
    body = res.get_json()
    assert body["key"].startswith("courses/1/cover/")
    assert body["upload_url"] == "https://r2.example/presigned-put"
    assert body["content_type"] == "image/png"
    assert calls["expires_in"] == 900
    # presigned URL is returned but the key is what the client persists
    assert "upload_url" in body and body["key"]


def test_presign_rejects_bad_content_type(media_app, monkeypatch):
    from src.routes import media_routes

    signed = []
    monkeypatch.setattr(
        media_routes.storage, "presign_put", lambda *a, **k: signed.append(a)
    )
    monkeypatch.setattr(media_routes, "_current_user", lambda: _user("instructor", 1))

    client = media_app.test_client()
    res = client.post(
        "/api/v1/media/presign-upload",
        json={"purpose": "cover", "course_id": 1, "filename": "a.exe",
              "content_type": "application/x-msdownload", "size": 100},
        headers={"Authorization": f"Bearer {_token(media_app)}"},
    )
    assert res.status_code == 400
    assert signed == []


def test_confirm_rejects_foreign_namespace(media_app, monkeypatch):
    from src.routes import media_routes

    monkeypatch.setattr(media_routes, "_current_user", lambda: _user("instructor", 1))
    head_calls = []
    monkeypatch.setattr(
        media_routes.storage, "head", lambda k: head_calls.append(k) or None
    )

    client = media_app.test_client()
    res = client.post(
        "/api/v1/media/confirm-upload",
        json={"purpose": "cover", "course_id": 1,
              "key": "courses/999/cover/abc.png"},
        headers={"Authorization": f"Bearer {_token(media_app)}"},
    )
    assert res.status_code == 403
    assert head_calls == []  # never even looked at the object


def test_confirm_missing_object_404(media_app, monkeypatch):
    from src.routes import media_routes

    monkeypatch.setattr(media_routes, "_current_user", lambda: _user("instructor", 1))
    monkeypatch.setattr(media_routes.storage, "head", lambda k: None)

    client = media_app.test_client()
    res = client.post(
        "/api/v1/media/confirm-upload",
        json={"purpose": "cover", "course_id": 1, "key": "courses/1/cover/abc.png"},
        headers={"Authorization": f"Bearer {_token(media_app)}"},
    )
    assert res.status_code == 404


def test_upload_direct_rejects_files_over_backend_limit(media_app, monkeypatch):
    from src.routes import media_routes

    monkeypatch.setattr(media_routes, "_current_user", lambda: _user("instructor", 1))
    big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (10 * 1024 * 1024 + 1)
    client = media_app.test_client()
    res = client.post(
        "/api/v1/media/upload",
        data={
            "purpose": "cover",
            "course_id": "1",
            "file": (_file(big, "big.png", "image/png"), "big.png"),
        },
        content_type="multipart/form-data",
        headers={"Authorization": f"Bearer {_token(media_app)}"},
    )
    assert res.status_code == 413
    assert "presign" in res.get_json()["message"]


def test_upload_direct_success(monkeypatch):
    """Server-side upload for small files (mocked R2)."""
    app = Flask(__name__)
    app.config["SECRET_KEY"] = "test"
    app.config["JWT_SECRET_KEY"] = "test-jwt"
    JWTManager(app)

    from src.routes import media_routes

    monkeypatch.setattr(
        media_routes,
        "_authorize_lesson_context",
        lambda user, course_id, lesson_id=None: (SimpleNamespace(id=course_id), None),
    )
    monkeypatch.setattr(media_routes, "_current_user", lambda: _user("instructor", 1))
    stored = {}
    monkeypatch.setattr(
        media_routes.storage,
        "upload_fileobj",
        lambda stream, key, ct: stored.update(key=key, ct=ct),
    )
    app.register_blueprint(media_routes.media_bp)

    client = app.test_client()
    res = client.post(
        "/api/v1/media/upload",
        data={
            "purpose": "cover",
            "course_id": "1",
            "file": (_file(PNG_BYTES, "a.png", "image/png"), "a.png"),
        },
        content_type="multipart/form-data",
        headers={"Authorization": f"Bearer {_token(app)}"},
    )
    assert res.status_code == 201
    body = res.get_json()
    assert body["key"].startswith("courses/1/cover/")
    assert stored["ct"] == "image/png"
