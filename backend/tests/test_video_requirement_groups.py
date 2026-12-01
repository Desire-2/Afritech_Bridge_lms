"""Regression tests for duplicate-video coverage and completion grandfathering.

A lesson can embed the same video twice (e.g. a recap). Requiring the learner
to watch identical media twice is a false blocker, so the video gate is
evaluated per DISTINCT URL. Lessons that already carry a persisted completion
must never be re-blocked by a live re-check — that is what stranded completed
modules behind a locked successor.
"""

import json
from types import SimpleNamespace

from src.routes.student_routes import (
    VIDEO_WATCH_COMPLETE_THRESHOLD,
    _apply_video_evidence,
    _derive_video_completed,
    _mixed_video_requirement_groups,
    _mixed_video_section_indices,
)
from src.services.lesson_completion_service import LessonCompletionService

DUPLICATE_VIDEO_CONTENT = json.dumps([
    {"type": "text", "content": "intro"},
    {"type": "video", "url": "https://www.youtube.com/watch?v=abc123"},
    {"type": "text", "content": "recap"},
    {"type": "video", "url": "https://youtu.be/abc123"},
])

DISTINCT_VIDEO_CONTENT = json.dumps([
    {"type": "video", "url": "https://www.youtube.com/watch?v=aaa"},
    {"type": "text", "content": "middle"},
    {"type": "video", "url": "https://www.youtube.com/watch?v=bbb"},
])


def _lesson(content_type: str, content_data):
    return SimpleNamespace(content_type=content_type, content_data=content_data)


def _completion(**overrides):
    base = dict(
        completed=False,
        video_progress=0.0,
        video_completed=False,
        video_watch_count=0,
        mixed_video_progress=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_duplicate_embeds_form_one_requirement_group():
    assert _mixed_video_section_indices(DUPLICATE_VIDEO_CONTENT) == [1, 3]
    assert _mixed_video_requirement_groups(DUPLICATE_VIDEO_CONTENT) == [[1, 3]]


def test_distinct_videos_form_separate_groups():
    assert _mixed_video_requirement_groups(DISTINCT_VIDEO_CONTENT) == [[0], [2]]


def test_youtube_url_shapes_normalize_to_same_video():
    variants = json.dumps([
        {"type": "video", "url": "https://www.youtube.com/watch?v=xyz789"},
        {"type": "video", "url": "https://youtu.be/xyz789?t=30"},
        {"type": "video", "url": "https://www.youtube.com/embed/xyz789"},
    ])
    assert _mixed_video_requirement_groups(variants) == [[0, 1, 2]]


def test_duplicate_video_completed_when_one_embed_is_watched():
    lesson = _lesson("mixed", DUPLICATE_VIDEO_CONTENT)
    for progress in ({"1": 95.0}, {"3": 95.0}):
        completion = _completion(mixed_video_progress=json.dumps(progress))
        assert _derive_video_completed(lesson, completion) is True

    completion = _completion(mixed_video_progress=json.dumps({"1": 95.0, "3": 50.0}))
    # Index 3 is the same video, so its low value does not matter.
    assert _derive_video_completed(lesson, completion) is True

    completion = _completion(mixed_video_progress=json.dumps({"1": 40.0}))
    assert _derive_video_completed(lesson, completion) is False


def test_distinct_videos_still_require_every_video():
    lesson = _lesson("mixed", DISTINCT_VIDEO_CONTENT)
    partial = _completion(mixed_video_progress=json.dumps({"0": 100.0}))
    assert _derive_video_completed(lesson, partial) is False

    both = _completion(mixed_video_progress=json.dumps({"0": 100.0, "2": 95.0}))
    assert _derive_video_completed(lesson, both) is True


def test_completed_lesson_without_watch_evidence_still_blocked(app):
    """Completion alone is not proof of watching; the gate stays meaningful."""
    with app.app_context():
        lesson = _lesson("mixed", DISTINCT_VIDEO_CONTENT)
        completion = _completion(completed=True, mixed_video_progress=None)
        assert LessonCompletionService._check_video_requirements(lesson, completion) is False


def test_completed_lesson_with_watch_evidence_is_healed(app):
    """A legacy completion with watch evidence must not block module unlock."""
    with app.app_context():
        lesson = _lesson("mixed", DISTINCT_VIDEO_CONTENT)
        completion = _completion(
            completed=True,
            video_progress=100.0,
            video_completed=True,
            mixed_video_progress=None,
        )
        assert LessonCompletionService._check_video_requirements(lesson, completion) is True
        healed = json.loads(completion.mixed_video_progress)
        assert healed == {"0": 100.0, "2": 100.0}
        assert completion.video_completed is True


def test_incomplete_lesson_without_coverage_still_blocked(app):
    with app.app_context():
        lesson = _lesson("mixed", DISTINCT_VIDEO_CONTENT)
        completion = _completion(completed=False, mixed_video_progress=None)
        assert LessonCompletionService._check_video_requirements(lesson, completion) is False


def test_incomplete_lesson_with_aggregate_only_is_not_healed(app):
    """Aggregate coverage alone is not proof every distinct video was watched."""
    with app.app_context():
        lesson = _lesson("mixed", DISTINCT_VIDEO_CONTENT)
        completion = _completion(
            completed=False,
            video_progress=100.0,
            mixed_video_progress=None,
        )
        assert LessonCompletionService._check_video_requirements(lesson, completion) is False


def test_incomplete_lesson_with_watch_grant_is_healed(app):
    """A server video_completed/watch_count grant survives even before the
    lesson's quiz/score work is finished."""
    with app.app_context():
        lesson = _lesson("mixed", DISTINCT_VIDEO_CONTENT)
        completion = _completion(
            completed=False,
            video_completed=True,
            mixed_video_progress=None,
        )
        assert LessonCompletionService._check_video_requirements(lesson, completion) is True
        healed = json.loads(completion.mixed_video_progress)
        assert healed == {"0": 100.0, "2": 100.0}


def test_completed_video_lesson_grandfathered_and_healed(app):
    with app.app_context():
        lesson = _lesson("video", None)
        completion = _completion(
            completed=True,
            video_progress=40.0,
            video_completed=True,
            video_watch_count=1,
        )
        assert LessonCompletionService._check_video_requirements(lesson, completion) is True
        assert completion.video_progress == 100.0
        assert completion.video_completed is True


def test_unwatched_video_lesson_without_completion_blocked(app):
    with app.app_context():
        lesson = _lesson("video", None)
        completion = _completion(
            completed=False,
            video_progress=VIDEO_WATCH_COMPLETE_THRESHOLD - 1,
        )
        assert LessonCompletionService._check_video_requirements(lesson, completion) is False


def test_video_evidence_preserves_existing_server_grant(app):
    """A re-watch snapshot must not clear a server-issued completion grant."""
    with app.app_context():
        lesson = _lesson("mixed", DISTINCT_VIDEO_CONTENT)
        completion = _completion(
            completed=False,
            video_completed=True,
            mixed_video_progress=None,
        )

        _apply_video_evidence(lesson, completion, {"mixed_video_progress": {"0": 12.0}})

        assert completion.video_completed is True
        assert _derive_video_completed(lesson, completion) is False


def test_video_evidence_derives_grant_from_full_coverage(app):
    with app.app_context():
        lesson = _lesson("mixed", DISTINCT_VIDEO_CONTENT)
        completion = _completion(completed=False, mixed_video_progress=None)

        _apply_video_evidence(
            lesson,
            completion,
            {"mixed_video_progress": {"0": 100.0, "2": 95.0}},
        )

        assert completion.video_completed is True
        assert completion.video_watch_count == 1
