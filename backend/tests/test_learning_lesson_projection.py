"""GET /api/v1/student/learning/courses/<id> must expose video_key (Phase 4).

The learn page reads `currentLesson.video_key` from this projection to decide
whether to resolve playback through a presigned URL. Without these additive
keys the player would silently fall back to `content_data`.

Additive only: asserts the new keys appear alongside the pre-existing lesson
keys, and that non-video lessons report nulls.
"""
from __future__ import annotations

import uuid

import pytest
from flask_jwt_extended import create_access_token

from src.models.course_models import Course, Module, Lesson, Enrollment
from src.models.student_models import ModuleProgress
from src.models.user_models import db, User, Role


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
        return user.id


def _scene(app, *, video_key, duration):
    """Instructor + published course + released module + lesson + student."""
    with app.app_context():
        instructor_id = _make_user(app, "instructor")
        student_id = _make_user(app, "student")
        course = Course(
            title=f"R2 projection {uuid.uuid4().hex[:8]}",
            description="projection test",
            instructor_id=instructor_id,
            is_published=True,
        )
        db.session.add(course)
        db.session.flush()
        module = Module(title="Module 1", course_id=course.id, is_published=True)
        db.session.add(module)
        db.session.flush()
        lesson = Lesson(
            title="Lesson 1",
            content_type="video" if video_key else "text",
            content_data="{}" if video_key else "<p>hello</p>",
            module_id=module.id,
            is_published=True,
            video_key=video_key,
            video_duration_seconds=duration,
        )
        db.session.add(lesson)
        enrollment = Enrollment(student_id=student_id, course_id=course.id)
        db.session.add(enrollment)
        db.session.flush()
        # Pre-create ModuleProgress: without it the route commits mid-request
        # and then closes the session (pre-existing learning_routes.py quirk),
        # which 500s on detached instances. See report note.
        db.session.add(
            ModuleProgress(
                student_id=student_id,
                module_id=module.id,
                enrollment_id=enrollment.id,
                status="in_progress",
            )
        )
        db.session.commit()
        return student_id, course.id


def _get(app, course_id: int, user_id: int):
    with app.app_context():
        token = create_access_token(identity=str(user_id))
    return app.test_client().get(
        f"/api/v1/student/learning/courses/{course_id}",
        headers={"Authorization": f"Bearer {token}"},
    )


def _first_lesson(body: dict) -> dict:
    modules = body["course"]["modules"]
    assert modules, "expected at least one module"
    lessons = modules[0]["lessons"]
    assert lessons, "expected at least one lesson"
    return lessons[0]


def test_video_key_and_duration_exposed(app):
    key = "courses/1/lessons/1/video/abc.mp4"
    student_id, course_id = _scene(app, video_key=key, duration=240.0)

    resp = _get(app, course_id, student_id)

    assert resp.status_code == 200, resp.get_json()
    lesson = _first_lesson(resp.get_json())
    assert lesson["video_key"] == key
    assert lesson["video_duration_seconds"] == 240.0
    # Pre-existing keys unchanged
    assert lesson["content_type"] == "video"
    assert "content_data" in lesson
    assert "is_published" in lesson


def test_lesson_without_video_gets_nulls(app):
    student_id, course_id = _scene(app, video_key=None, duration=None)

    resp = _get(app, course_id, student_id)

    assert resp.status_code == 200, resp.get_json()
    lesson = _first_lesson(resp.get_json())
    assert lesson["video_key"] is None
    assert lesson["video_duration_seconds"] is None
