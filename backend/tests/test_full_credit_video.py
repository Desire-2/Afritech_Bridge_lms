"""Regression tests: full credit must carry video coverage (incl. mixed)."""
import json
import uuid

import pytest

from src.models.course_models import Course, Module, Lesson, Enrollment
from src.models.student_models import LessonCompletion, ModuleProgress
from src.models.user_models import User, Role, db
from src.services.full_credit_service import FullCreditService


MIXED_CONTENT = json.dumps([
    {"type": "text", "content": "intro"},
    {"type": "video", "url": "https://www.youtube.com/watch?v=aaa"},
    {"type": "text", "content": "middle"},
    {"type": "video", "url": "https://www.youtube.com/watch?v=bbb"},
])


@pytest.fixture()
def env(app):
    with app.app_context():
        db.create_all()
        suffix = uuid.uuid4().hex[:10]

        student_role = Role.query.filter_by(name="student").first()
        if student_role is None:
            student_role = Role(name="student")
            db.session.add(student_role)
            db.session.flush()
        instructor_role = Role.query.filter_by(name="instructor").first()
        if instructor_role is None:
            instructor_role = Role(name="instructor")
            db.session.add(instructor_role)
            db.session.flush()

        def make_user(prefix, role):
            u = User(username=f"{prefix}_{suffix}", email=f"{prefix}_{suffix}@example.test", role_id=role.id)
            u.set_password("Password123!")
            db.session.add(u)
            db.session.flush()
            return u

        student = make_user("fc_student", student_role)
        instructor = make_user("fc_inst", instructor_role)

        course = Course(title=f"FC {suffix}", description="d", instructor_id=instructor.id,
                        is_published=True, enrollment_type="free")
        db.session.add(course)
        db.session.flush()

        module = Module(title=f"Mod {suffix}", description="m", course_id=course.id, order=1, is_published=True)
        db.session.add(module)
        db.session.flush()

        lesson = Lesson(title=f"Lesson {suffix}", content_type="mixed", content_data=MIXED_CONTENT,
                        module_id=module.id, order=1, is_published=True)
        db.session.add(lesson)
        db.session.flush()

        enrollment = Enrollment(student_id=student.id, course_id=course.id, status="active", progress=0.0)
        db.session.add(enrollment)
        db.session.commit()

        ids = {"student_id": student.id, "course_id": course.id, "module_id": module.id,
               "lesson_id": lesson.id, "instructor_id": instructor.id, "enrollment_id": enrollment.id}
    yield {"app": app, **ids}
    with app.app_context():
        db.session.rollback()


def test_full_credit_carries_mixed_video_progress(env):
    with env["app"].app_context():
        result = FullCreditService.give_module_full_credit(
            env["student_id"], env["module_id"], env["instructor_id"], env["enrollment_id"]
        )
        assert result.get("success") is True, result
        lc = LessonCompletion.query.filter_by(student_id=env["student_id"], lesson_id=env["lesson_id"]).first()
        assert lc is not None
        assert lc.video_completed is True
        assert lc.video_progress == 100.0
        assert lc.video_watch_count >= 1
        import json as _json
        stored = _json.loads(lc.mixed_video_progress)
        assert stored["1"] == 100.0 or stored["1"]["progress"] == 100.0
        assert stored["3"] == 100.0 or stored["3"]["progress"] == 100.0