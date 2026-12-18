"""Unit tests for the R2 storage service layer (src/services/storage.py).

The boto3 client is mocked — no network access, no credentials required.
"""
import os
import sys
import io
import pytest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.services import storage
from src.services.storage import (
    StorageError,
    StorageNotFound,
    StoragePermissionDenied,
    StorageUnavailable,
    build_client,
    copy,
    delete,
    delete_many,
    head,
    list_prefix,
    make_key,
    presign_get,
    presign_put,
    prefix_for_delete,
    safe_key_for_log,
    sanitize_extension,
    upload_bytes,
    upload_fileobj,
    validate_key,
)


@pytest.fixture(autouse=True)
def r2_env(monkeypatch):
    monkeypatch.setenv("R2_ACCOUNT_ID", "testaccount")
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "testkey")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "testsecret")
    monkeypatch.setenv("R2_BUCKET", "lms")
    storage.reset_client_for_testing()
    yield
    storage.reset_client_for_testing()


@pytest.fixture
def client_mock():
    mock = MagicMock()
    with patch.object(storage, "build_client", return_value=mock):
        yield mock


# ---------------------------------------------------------------------------
# Client construction
# ---------------------------------------------------------------------------

def test_build_client_singleton():
    c1 = build_client()
    c2 = build_client()
    assert c1 is c2


def test_build_client_missing_credentials(monkeypatch):
    storage.reset_client_for_testing()
    monkeypatch.delenv("R2_ACCOUNT_ID")
    with pytest.raises(StorageUnavailable):
        build_client()


def test_build_client_uses_r2_endpoint_and_s3v4(monkeypatch):
    storage.reset_client_for_testing()
    with patch("src.services.storage.boto3.client") as boto_client:
        build_client()
        kwargs = boto_client.call_args.kwargs
        assert kwargs["endpoint_url"] == "https://testaccount.r2.cloudflarestorage.com"
        assert kwargs["config"].signature_version == "s3v4"
        assert kwargs["config"].region_name == "auto"


# ---------------------------------------------------------------------------
# Key generation & sanitization
# ---------------------------------------------------------------------------

def test_make_key_cover_uses_uuid_not_client_filename():
    key = make_key("cover", course_id=7, media_type="image", filename="my photo.JPG")
    assert key.startswith("courses/7/cover/")
    name = key.rsplit("/", 1)[-1]
    assert name.endswith(".jpg")
    assert "my%20" not in key and "photo" not in key
    assert len(name.split(".")[0]) == 32  # uuid4().hex


def test_make_key_lesson_video():
    key = make_key("lesson_video", course_id=1, lesson_id=2, media_type="video", filename="lecture.mov")
    assert key == key.replace(" ", "")
    assert key.startswith("courses/1/lessons/2/video/")
    assert key.endswith(".mov")


def test_make_key_submission_and_avatar():
    sub = make_key("submission", course_id=3, user_id=9, media_type="document", filename="a.pdf")
    assert sub.startswith("submissions/3/9/")
    av = make_key("avatar", user_id=9, media_type="image", filename="a.png")
    assert av.startswith("avatars/9/")


def test_sanitize_extension_rejects_unknown():
    with pytest.raises(StorageError):
        sanitize_extension("evil.php", "image")
    with pytest.raises(StorageError):
        sanitize_extension("noextension", "video")
    with pytest.raises(StorageError):
        sanitize_extension("../../etc/passwd", "image")


def test_sanitize_extension_allowlist_per_media_type():
    assert sanitize_extension("x.jpeg", "image") == "jpeg"
    with pytest.raises(StorageError):
        sanitize_extension("x.mp4", "image")  # video ext not allowed for image


def test_validate_key_rejects_traversal_and_control_chars():
    with pytest.raises(StorageError):
        validate_key("courses/../../etc/passwd")
    with pytest.raises(StorageError):
        validate_key("/leading/slash")
    with pytest.raises(StorageError):
        validate_key("bad\x00key")
    with pytest.raises(StorageError):
        validate_key("")
    with pytest.raises(StorageError):
        validate_key("trailing/")
    assert validate_key("courses/1/cover/abc.jpg") == "courses/1/cover/abc.jpg"


def test_make_key_rejects_unicode_lookalike_ext():
    # non-ascii extension fails the strict key charset
    with pytest.raises(StorageError):
        sanitize_extension("file.j\u0430pg", "image")


def test_prefix_for_delete():
    assert prefix_for_delete("course", course_id=5) == "courses/5/"
    assert prefix_for_delete("lesson", course_id=5, lesson_id=9) == "courses/5/lessons/9/"


def test_safe_key_for_log_redacts_user_ids():
    assert "42" not in safe_key_for_log("submissions/3/42/abc.pdf")
    assert safe_key_for_log("courses/3/cover/abc.jpg") == "courses/3/cover/abc.jpg"


# ---------------------------------------------------------------------------
# Operations (mocked client)
# ---------------------------------------------------------------------------

def test_upload_fileobj_streams_and_sets_content_type(client_mock):
    buf = io.BytesIO(b"data")
    upload_fileobj(buf, "courses/1/cover/a.jpg", "image/jpeg")
    client_mock.upload_fileobj.assert_called_once()
    args, kwargs = client_mock.upload_fileobj.call_args
    assert args[1] == "lms"
    assert args[2] == "courses/1/cover/a.jpg"
    assert kwargs["ExtraArgs"]["ContentType"] == "image/jpeg"


def test_upload_fileobj_rejects_bad_key(client_mock):
    with pytest.raises(StorageError):
        upload_fileobj(io.BytesIO(b"x"), "../evil", "image/jpeg")
    client_mock.upload_fileobj.assert_not_called()


def test_upload_bytes(client_mock):
    upload_bytes(b"hi", "courses/1/cover/a.png", "image/png")
    kwargs = client_mock.put_object.call_args.kwargs
    assert kwargs["Bucket"] == "lms"
    assert kwargs["Key"] == "courses/1/cover/a.png"
    assert kwargs["ContentType"] == "image/png"


def test_presign_get_clamps_expiry(client_mock):
    client_mock.generate_presigned_url.return_value = "https://signed"
    assert presign_get("courses/1/cover/a.jpg", expires_in=0) == "https://signed"
    assert client_mock.generate_presigned_url.call_args.kwargs["ExpiresIn"] == 1
    presign_get("courses/1/cover/a.jpg", expires_in=9_999_999)
    assert client_mock.generate_presigned_url.call_args.kwargs["ExpiresIn"] == 604800


def test_presign_get_never_logs_url(client_mock):
    client_mock.generate_presigned_url.return_value = "https://secret-signed-url"
    with patch.object(storage.logger, "info") as log:
        presign_get("courses/1/cover/a.jpg", expires_in=60)
        for call in log.call_args_list:
            assert "secret-signed-url" not in str(call)


def test_presign_put_signs_content_type(client_mock):
    client_mock.generate_presigned_url.return_value = "https://put"
    presign_put("courses/1/lessons/2/video/v.mp4", "video/mp4", expires_in=900)
    params = client_mock.generate_presigned_url.call_args.kwargs["Params"]
    assert params["ContentType"] == "video/mp4"
    assert params["Bucket"] == "lms"


def test_head_returns_none_on_404(client_mock):
    from botocore.exceptions import ClientError
    client_mock.head_object.side_effect = ClientError(
        {"Error": {"Code": "404", "Message": "nf"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
        "HeadObject",
    )
    assert head("courses/1/cover/missing.jpg") is None


def test_head_translates_access_denied(client_mock):
    from botocore.exceptions import ClientError
    client_mock.head_object.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "no"}, "ResponseMetadata": {"HTTPStatusCode": 403}},
        "HeadObject",
    )
    with pytest.raises(StoragePermissionDenied):
        head("courses/1/cover/a.jpg")


def test_delete_many_chunks_and_validates(client_mock):
    keys = [f"courses/1/lessons/2/video/{i}.mp4" for i in range(1001)]
    assert delete_many(keys) == 1001
    assert client_mock.delete_objects.call_count == 2


def test_list_prefix_paginates(client_mock):
    page1 = {"Contents": [{"Key": "courses/1/cover/a.jpg", "Size": 10}]}
    page2 = {"Contents": [{"Key": "courses/1/cover/b.jpg", "Size": 20}]}
    pag = MagicMock()
    pag.paginate.return_value = [page1, page2]
    client_mock.get_paginator.return_value = pag
    objs = list_prefix("courses/1/")
    assert len(objs) == 2
    client_mock.get_paginator.assert_called_once_with("list_objects_v2")
    pag.paginate.assert_called_once_with(Bucket="lms", Prefix="courses/1/")


def test_copy(client_mock):
    copy("courses/1/lessons/2/video/a.mp4", "courses/1/lessons/2/video/b.mp4")
    kwargs = client_mock.copy_object.call_args.kwargs
    assert kwargs["Key"] == "courses/1/lessons/2/video/b.mp4"


def test_connection_errors_become_storage_unavailable(client_mock):
    from botocore.exceptions import EndpointConnectionError
    client_mock.put_object.side_effect = EndpointConnectionError(endpoint_url="https://x")
    with pytest.raises(StorageUnavailable):
        upload_bytes(b"x", "courses/1/cover/a.png", "image/png")
