"""GET /student/lessons/<id>/progress — additive video fields (Phase 4).

The R2 player resumes from the saved position, so the GET response must
expose the video_* columns the POST endpoint already stores. Covers both
branches: existing completion record (saved values) and no record (zeros),
and asserts the pre-existing keys are unchanged.
"""
from __future__ import annotations

import uuid

import pytest
from flask_jwt_extended import create_access_token

from src.models.course_models import Course, Module, Lesson, Enrollment
from src.models.student_models import LessonCompletion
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


def _scene(app):
    """Instructor + published course + module + lesson + enrolled student."""
    with app.app_context():
        instructor_id = _make_user(app, "instructor")
        student_id = _make_user(app, "student")
        course = Course(
            title=f"R2 progress course {uuid.uuid4().hex[:8]}",
            description="progress test",
            instructor_id=instructor_id,
            is_published=True,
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
        )
        db.session.add(lesson)
        db.session.add(Enrollment(student_id=student_id, course_id=course.id))
        db.session.commit()
        return student_id, lesson.id


def _get(app, lesson_id: int, user_id: int):
    with app.app_context():
        token = create_access_token(identity=str(user_id))
    return app.test_client().get(
        f"/api/v1/student/lessons/{lesson_id}/progress",
        headers={"Authorization": f"Bearer {token}"},
    )


def test_no_record_returns_zero_video_fields(app):
    student_id, lesson_id = _scene(app)
    resp = _get(app, lesson_id, student_id)

    assert resp.status_code == 200, resp.get_json()
    progress = resp.get_json()["progress"]
    # Additive Phase 4 keys present with zero values
    assert progress["video_current_time"] == 0
    assert progress["video_progress"] == 0
    assert progress["video_duration"] == 0
    assert progress["video_completed"] is False
    # Pre-existing keys untouched
    assert progress["reading_progress"] == 0
    assert "lesson_score" in progress
    assert "score_breakdown" in progress


def test_existing_record_returns_saved_video_fields(app):
    student_id, lesson_id = _scene(app)
    with app.app_context():
        db.session.add(
            LessonCompletion(
                student_id=student_id,
                lesson_id=lesson_id,
                video_current_time=123.5,
                video_progress=77.0,
                video_duration=300.0,
                video_completed=True,
                completed=True,
            )
        )
        db.session.commit()

    resp = _get(app, lesson_id, student_id)

    assert resp.status_code == 200, resp.get_json()
    progress = resp.get_json()["progress"]
    assert progress["video_current_time"] == 123.5
    assert progress["video_progress"] == 77.0
    assert progress["video_duration"] == 300.0
    assert progress["video_completed"] is True
    assert progress["completed"] is True  # pre-existing key unchanged


def test_requires_enrollment(app):
    student_id, lesson_id = _scene(app)
    outsider_id = _make_user(app, "student")  # not enrolled
    resp = _get(app, lesson_id, outsider_id)
    assert resp.status_code == 403
