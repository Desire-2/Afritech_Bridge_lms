from ..utils.time_utils import now_local
# Enhanced Student API Routes for Afritec Bridge LMS

from flask import Blueprint, request, jsonify, current_app
from flask_jwt_extended import jwt_required, get_jwt_identity
from datetime import datetime
import json
import logging
import re
from urllib.parse import parse_qs, urlsplit
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from ..models.user_models import db, User, Role
from ..models.course_models import Course, Module, Lesson, Enrollment, Quiz, Submission, Assignment, AssignmentSubmission, Project, ProjectSubmission, TeamChatMessage, Announcement, ApplicationWindow, CohortModuleRelease
from ..models.course_application import CourseApplication
from ..models.quiz_progress_models import QuizAttempt, UserAnswer
from ..models.student_models import (
    LessonCompletion, UserProgress, StudentNote, Badge, UserBadge,
    StudentBookmark, StudentLessonBookmark, StudentForum, ForumPost, ModuleProgress,
    Certificate, SkillBadge, StudentSkillBadge
)
from ..models.achievement_models import UserAchievement, Achievement
from ..services.aage.submission_dispatch import enqueue_for_submission
from ..services.grading_feedback import (
    assignment_revision_state, stored_feedback_text,
)
from ..services.project_scoring_service import find_team_submission
from ..utils.submission_files import serialize_submission_files

# Set up logging
logger = logging.getLogger(__name__)

# Helper for role checking
from functools import wraps

def role_required(roles):
    def decorator(f):
        @wraps(f)
        @jwt_required()
        def decorated_function(*args, **kwargs):
            current_user_id = int(get_jwt_identity())  # Convert string back to int
            user = User.query.get(current_user_id)
            if not user or not user.role or user.role.name not in roles:
                return jsonify({"message": "User does not have the required role(s)"}), 403
            return f(*args, **kwargs)
        return decorated_function
    return decorator

def student_required(f):
    @wraps(f)
    @jwt_required()
    def decorated_function(*args, **kwargs):
        current_user_id = int(get_jwt_identity())  # Convert string back to int
        user = User.query.get(current_user_id)
        if not user or not user.role or user.role.name != 'student':
            return jsonify({"message": "Student access required"}), 403
        return f(*args, **kwargs)
    return decorated_function

student_bp = Blueprint("student_bp", __name__, url_prefix="/api/v1/student")

def _enforce_module_release_access(lesson, enrollment):
    """
    Block access to lessons in modules that are not yet released for the
    learner's cohort (drip / manual release settings).
    Returns an error response (or None when access is allowed).
    """
    from ..services.enrollment_progress_service import EnrollmentProgressService
    if not EnrollmentProgressService.is_module_released(lesson.module, enrollment):
        return jsonify({
            "message": "This module has not been released yet for your cohort",
            "error_code": "module_not_released",
            "module_id": lesson.module_id
        }), 403
    return None


def _enforce_enrollment_access(enrollment):
    """Block mutations for suspended/terminated/unpaid enrollments (M-7).

    Reuses the same WaitlistService rules as the learning-path routes so the
    two route families cannot disagree about who may write progress.
    Returns an error response (or None when access is allowed).
    """
    from ..services.waitlist_service import WaitlistService
    access_allowed, access_reason = WaitlistService.is_enrollment_access_allowed(enrollment)
    if access_allowed:
        return None
    reason_lower = (access_reason or "").lower()
    if 'terminated' in reason_lower or 'suspended' in reason_lower:
        return jsonify({
            "message": access_reason,
            "error_code": "enrollment_blocked"
        }), 403
    if 'cohort has not started' in reason_lower:
        return jsonify({
            "message": access_reason,
            "error_code": "cohort_not_started"
        }), 403
    return jsonify({
        "message": access_reason or "Payment required to continue",
        "error_code": "payment_required"
    }), 402


# --- Video / progress validation constants -------------------------------
# Mirrors frontend VIDEO_WATCH_COMPLETE_THRESHOLD and the
# LessonCompletion.video_completed column comment (90%+ threshold).
VIDEO_WATCH_COMPLETE_THRESHOLD = 90.0

# Weights of the established client-side engagement formula
# (useProgressTracking.updateReadingProgress, video-lesson branch).
# The server cannot observe interactions/section navigation, so it derives a
# conservative FLOOR from evidence it can validate: watched coverage, scroll
# and time-spent. The client-reported value may still be higher (it includes
# interactions); the stored value is the max of the two, never a decrease.
_ENGAGEMENT_VIDEO_WEIGHT = 0.40
_ENGAGEMENT_SCROLL_WEIGHT = 0.10
_ENGAGEMENT_TIME_WEIGHT = 0.15       # min(time_spent/600, 1)
_ENGAGEMENT_CONSISTENCY_WEIGHT = 0.05  # min(time_spent/300, 1)


def _coerce_float(value, lo=None, hi=None):
    """Return a finite float, or None when the value is unusable.

    Rejects NaN/Infinity (JSON allows them via some serializers) and strings
    that do not parse cleanly, so a malformed client payload can never write
    garbage into the progress columns.
    """
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result or result in (float('inf'), float('-inf')):
        return None
    if lo is not None and result < lo:
        return lo
    if hi is not None and result > hi:
        return hi
    return result


def _engagement_floor_from_evidence(video_coverage, scroll_progress, time_spent):
    """Conservative server-derived engagement lower bound (0-100).

    Reuses the existing video-lesson engagement weights with only the factors
    the backend can validate. Interactions and section navigation are unknown
    server-side, so their weight contributes 0 — the floor is always <= what
    a fully-engaged client session would report.
    """
    video_part = max(0.0, min(100.0, video_coverage or 0.0)) / 100.0
    scroll_part = max(0.0, min(100.0, scroll_progress or 0.0)) / 100.0
    time_part = min(max(time_spent or 0, 0) / 600.0, 1.0)
    consistency_part = min(max(time_spent or 0, 0) / 300.0, 1.0)
    score = (
        video_part * _ENGAGEMENT_VIDEO_WEIGHT
        + scroll_part * _ENGAGEMENT_SCROLL_WEIGHT
        + time_part * _ENGAGEMENT_TIME_WEIGHT
        + consistency_part * _ENGAGEMENT_CONSISTENCY_WEIGHT
    ) * 100.0
    return max(0.0, min(100.0, score))


def _sanitize_mixed_video_progress(raw):
    """Validate a client mixed_video_progress payload.

    Accepts {index: coverage} or {index: {progress, currentTime, completed}}.
    Returns {str(index): float coverage 0-100} (plus the full dict for
    structured values), or None when the payload is unusable. Non-finite,
    negative and >100 values are clamped/rejected so garbage cannot persist.
    """
    if not isinstance(raw, dict):
        return None
    cleaned = {}
    for key, value in raw.items():
        try:
            idx = int(key)
        except (TypeError, ValueError):
            continue
        if idx < 0:
            continue
        if isinstance(value, dict):
            coverage = _coerce_float(value.get('progress'), lo=0.0, hi=100.0)
            if coverage is None:
                continue
            entry = {k: v for k, v in value.items() if k in ('progress', 'currentTime', 'completed')}
            entry['progress'] = coverage
            current_time = _coerce_float(value.get('currentTime'), lo=0.0)
            if current_time is not None:
                entry['currentTime'] = current_time
            entry['completed'] = bool(value.get('completed')) or coverage >= VIDEO_WATCH_COMPLETE_THRESHOLD
            cleaned[str(idx)] = entry
        else:
            coverage = _coerce_float(value, lo=0.0, hi=100.0)
            if coverage is None:
                continue
            cleaned[str(idx)] = coverage
    return cleaned or None


def _parse_mixed_sections(content_data):
    """Parse mixed/text lesson storage into a list of section-like dicts.

    Accepts a bare array (canonical or legacy) and the older ``{"sections":
    [...]}`` wrapper the frontend also understands. Returns None when the
    payload is not structured lesson content (e.g. markdown text lessons).
    """
    try:
        parsed = json.loads(content_data) if content_data else None
    except (TypeError, ValueError):
        return None
    if isinstance(parsed, dict):
        parsed = parsed.get('sections')
    return parsed if isinstance(parsed, list) else None


def _mixed_video_blocks(content_data):
    """(coverage_index, url) for every video block in mixed-content lessons.

    Mirrors the frontend contract in ``frontend/src/lib/lesson-content.ts``:

    - LEGACY FLAT: ``[{type: "video", ...}, ...]`` — the index is the position
      in the flat array, unchanged.
    - CANONICAL: ``[{id, type: "section", title, blocks: [...]}, ...]`` — a
      section with a non-empty title contributes one phantom "heading" slot
      first (exactly where its legacy ``heading`` block used to sit), then one
      slot per block. Therefore the recorded indices for legacy content stay
      valid after the storage format becomes canonical.

    None when the payload cannot be parsed as structured sections.
    """
    parsed = _parse_mixed_sections(content_data)
    if parsed is None:
        return None

    blocks = []
    coverage = 0
    for section in parsed:
        if not isinstance(section, dict):
            coverage += 1
            continue

        section_blocks = section.get('blocks')
        if isinstance(section_blocks, list):
            # Canonical section object: phantom heading slot + one per block.
            title = section.get('title')
            if isinstance(title, str) and title.strip():
                coverage += 1
            for block in section_blocks:
                if isinstance(block, dict) and block.get('type') == 'video':
                    url = block.get('url') or block.get('content') or ''
                    blocks.append((coverage, str(url)))
                coverage += 1
            continue

        if section.get('type') == 'video':
            url = section.get('url') or section.get('content') or ''
            blocks.append((coverage, str(url)))
        coverage += 1

    return blocks


def _mixed_video_section_indices(content_data):
    """Video coverage indices for mixed-content lessons (legacy helper)."""
    blocks = _mixed_video_blocks(content_data)
    if blocks is None:
        return None
    return [index for index, _ in blocks]


def _normalize_video_key(url):
    """Stable identity for a video URL so duplicate embeds share coverage.

    A lesson frequently embeds the same video twice (e.g. a chapter recap).
    Requiring the learner to watch the identical media twice is a false
    blocker, so coverage is grouped by provider/id where possible.
    """
    raw = (url or '').strip()
    if not raw:
        return ''
    if raw.startswith('//'):
        raw = 'https:' + raw
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return raw.split('?')[0].split('#')[0].lower()

    host = (parsed.hostname or '').lower()
    if host.startswith('www.'):
        host = host[4:]
    path = parsed.path or ''

    if host == 'youtu.be':
        video_id = path.strip('/')
        return f'youtube:{video_id}' if video_id else ''
    if host.endswith('youtube.com') or host.endswith('youtube-nocookie.com'):
        video_id = parse_qs(parsed.query).get('v', [''])[0]
        if not video_id:
            match = re.search(r'/(?:embed|shorts|live|v)/([^/?#]+)', path)
            video_id = match.group(1) if match else ''
        return f'youtube:{video_id}' if video_id else f'{host}{path.rstrip("/")}'
    if host == 'vimeo.com' or host.endswith('.vimeo.com'):
        match = re.search(r'/(\d+)', path)
        return f'vimeo:{match.group(1)}' if match else f'{host}{path.rstrip("/")}'
    return f'{host}{path.rstrip("/")}'


def _mixed_video_requirement_groups(content_data):
    """Group coverage indices that point at the SAME media URL.

    The video gate is satisfied per group: one index at the completion
    threshold satisfies every duplicate embed of that URL.
    """
    blocks = _mixed_video_blocks(content_data)
    if not blocks:
        return []

    groups = {}
    order = []
    for index, url in blocks:
        key = _normalize_video_key(url) or f'__index__:{index}'
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(index)
    return [groups[key] for key in order]


def _mixed_video_coverage_at(mixed_progress, index):
    """Coverage (0-100) recorded for a mixed-content video section index."""
    if not isinstance(mixed_progress, dict):
        return 0.0
    entry = mixed_progress.get(str(index), mixed_progress.get(index))
    if isinstance(entry, dict):
        return _coerce_float(entry.get('progress'), lo=0.0, hi=100.0) or 0.0
    return _coerce_float(entry, lo=0.0, hi=100.0) or 0.0


def _load_stored_mixed_video_progress(lesson_completion):
    """Parse the stored per-index coverage JSON into a dict (never raises)."""
    try:
        stored = json.loads(lesson_completion.mixed_video_progress) \
            if lesson_completion.mixed_video_progress else {}
    except (TypeError, ValueError):
        stored = {}
    return stored if isinstance(stored, dict) else {}


def _derive_video_completed(lesson, lesson_completion):
    """Authoritative video-completion flag derived from persisted coverage.

    Mixed (and text lessons with embedded videos) require EVERY distinct video
    to reach the watch threshold; duplicate embeds of the same URL share
    coverage (see ``_mixed_video_requirement_groups``). Single-video lessons
    use the shared coverage. The client's ``video_completed`` flag is never
    trusted.
    """
    groups = _mixed_video_requirement_groups(lesson.content_data)
    if groups:
        stored = _load_stored_mixed_video_progress(lesson_completion)
        return all(
            any(
                _mixed_video_coverage_at(stored, index) >= VIDEO_WATCH_COMPLETE_THRESHOLD
                for index in group
            )
            for group in groups
        )
    return (lesson_completion.video_progress or 0.0) >= VIDEO_WATCH_COMPLETE_THRESHOLD


def _apply_video_evidence(lesson, lesson_completion, data):
    """Merge validated video telemetry into a completion record.

    Coverage is monotonic (per-key ``max`` for mixed content), resume position
    is never reset to zero, and ``video_completed`` is re-derived from the
    merged evidence. Returns True when unique coverage increased.
    """
    coverage_changed = False

    if 'video_progress' in data:
        new_video = _coerce_float(data['video_progress'], lo=0.0, hi=100.0)
        if new_video is not None and new_video > (lesson_completion.video_progress or 0.0):
            lesson_completion.video_progress = new_video
            coverage_changed = True

    if 'video_current_time' in data:
        new_pos = _coerce_float(data['video_current_time'], lo=0.0)
        if new_pos is not None and new_pos > 0:
            known_duration = lesson_completion.video_duration or _coerce_float(
                data.get('video_duration'), lo=0.0
            )
            if known_duration and known_duration > 0:
                new_pos = min(new_pos, known_duration)
            lesson_completion.video_current_time = new_pos

    if 'video_duration' in data:
        new_duration = _coerce_float(data['video_duration'], lo=0.0)
        if new_duration is not None and new_duration > 0:
            lesson_completion.video_duration = new_duration

    if 'mixed_video_progress' in data:
        incoming = _sanitize_mixed_video_progress(data['mixed_video_progress'])
        if incoming is not None:
            existing = _load_stored_mixed_video_progress(lesson_completion)
            for idx_key, value in incoming.items():
                new_cov = value['progress'] if isinstance(value, dict) else value
                old_entry = existing.get(idx_key)
                old_cov = old_entry.get('progress') if isinstance(old_entry, dict) else old_entry
                old_cov = _coerce_float(old_cov, lo=0.0, hi=100.0) or 0.0
                new_cov = _coerce_float(new_cov, lo=0.0, hi=100.0) or 0.0
                if new_cov > old_cov:
                    existing[idx_key] = value
                    coverage_changed = True
                elif new_cov == old_cov and isinstance(value, dict):
                    # Keep richer telemetry without regressing coverage.
                    existing[idx_key] = value
            lesson_completion.mixed_video_progress = json.dumps(existing)

    derived_completed = _derive_video_completed(lesson, lesson_completion)
    previously_completed = bool(lesson_completion.video_completed)
    # A lesson that was already granted video completion keeps its flag: the
    # live gate governs NEW completions and must never revoke an existing
    # grant (legacy rows often lost their per-index coverage before the map
    # existed). `previously_completed` is the SERVER flag, never the client's.
    effective_completed = derived_completed or previously_completed
    if effective_completed != previously_completed:
        lesson_completion.video_completed = effective_completed
        if effective_completed:
            # Count completed watches on the false->true transition only.
            lesson_completion.video_watch_count = (
                lesson_completion.video_watch_count or 0
            ) + 1
            lesson_completion.video_last_watched = now_local()

    return coverage_changed


# --- Student Dashboard Routes ---



def _attach_rubric_to_dict(item_dict: dict) -> None:
    """
    If item_dict has a rubric_id, attach the full rubric data (with criteria)
    to the dict under the 'rubric' key. Mutates item_dict in place.
    """
    rubric_id = item_dict.get('rubric_id')
    if not rubric_id:
        return
    from ..models.grading_models import Rubric
    rubric = Rubric.query.get(rubric_id)
    if rubric:
        item_dict['rubric'] = rubric.to_dict()

@student_bp.route("/dashboard", methods=["GET"])
@student_required
def get_student_dashboard():
    """Get comprehensive dashboard data for student"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    
    # Get enrolled courses with progress
    enrollments = Enrollment.query.filter_by(student_id=current_user_id).all()
    enrolled_courses = []
    
    for enrollment in enrollments:
        course_data = enrollment.course.to_dict()
        # Live published-course progress — the cached enrollment.progress
        # lags behind content changes and made the dashboard report
        # "Course Completed!" while the certificate surfaces (which
        # recompute live) reported the course as incomplete.
        from ..services.enrollment_progress_service import EnrollmentProgressService
        live = EnrollmentProgressService.live_completion(enrollment)
        course_data['progress'] = round(live['progress'] * 100, 1)
        course_data['course_completed'] = live['is_complete']
        course_data['enrollment_date'] = enrollment.enrollment_date.isoformat()
        course_data['enrollment_id'] = enrollment.id
        # Cohort fields
        course_data['cohort_label'] = enrollment.cohort_label
        course_data['cohort_start_date'] = enrollment.cohort_start_date.isoformat() if enrollment.cohort_start_date else None
        course_data['cohort_end_date'] = enrollment.cohort_end_date.isoformat() if enrollment.cohort_end_date else None
        course_data['migrated_from_window_id'] = enrollment.migrated_from_window_id

        # Cohort-level payment/access details (the single source of truth)
        from ..services.waitlist_service import WaitlistService
        cohort_payment_info = WaitlistService.get_enrollment_cohort_payment_info(enrollment)
        course_data.update(cohort_payment_info)
        
        # Get current lesson
        user_progress = UserProgress.query.filter_by(
            user_id=current_user_id, 
            course_id=enrollment.course_id
        ).first()
        
        if user_progress and user_progress.current_lesson:
            course_data['current_lesson'] = user_progress.current_lesson.title
        else:
            # Get first incomplete lesson
            first_module = enrollment.course.modules.order_by(Module.order).first()
            if first_module:
                first_lesson = first_module.lessons.order_by(Lesson.order).first()
                if first_lesson:
                    course_data['current_lesson'] = first_lesson.title
        
        enrolled_courses.append(course_data)
    
    # Get statistics
    total_courses = len(enrolled_courses)
    completed_courses = len([c for c in enrolled_courses if c.get('course_completed')])
    
    # Get total study time
    total_time = db.session.query(db.func.sum(UserProgress.total_time_spent)).filter_by(
        user_id=current_user_id
    ).scalar() or 0
    
    # Get achievements using new achievement system
    user_achievements = UserAchievement.query.filter_by(user_id=current_user_id)\
        .options(db.joinedload(UserAchievement.course))\
        .order_by(UserAchievement.earned_at.desc()).limit(10).all()
    achievements = [ua.to_dict() for ua in user_achievements]
    
    # Get recent activity (recent lesson completions)
    recent_completions = LessonCompletion.query.filter_by(
        student_id=current_user_id,
        completed=True
    ).order_by(LessonCompletion.completed_at.desc()).limit(5).all()
    
    recent_activity = []
    for completion in recent_completions:
        if not completion.completed_at:
            continue
        recent_activity.append({
            'type': 'lesson_completion',
            'lesson_title': completion.lesson.title,
            'course_title': completion.lesson.module.course.title,
            'completed_at': completion.completed_at.isoformat()
        })
    
    return jsonify({
        'enrolled_courses': enrolled_courses,
        'stats': {
            'total_courses': total_courses,
            'completed_courses': completed_courses,
            'hours_spent': total_time // 3600,  # Convert seconds to hours
            'achievements': len(achievements)
        },
        'achievements': achievements,
        'recent_activity': recent_activity
    }), 200

# --- My Learning Routes ---
@student_bp.route("/learning", methods=["GET"])
@student_required
def get_my_learning():
    """Get all enrolled courses with detailed progress"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    
    enrollments = Enrollment.query.filter_by(student_id=current_user_id).all()
    courses = []
    
    for enrollment in enrollments:
        course = enrollment.course
        
        # Get user for role checking
        user = User.query.get(current_user_id)
        is_instructor = user.role.name == 'instructor' and course.instructor_id == current_user_id
        is_admin = user.role.name == 'admin'
        
        # Use for_student=True unless user is instructor/admin viewing their own course
        for_student = not (is_instructor or is_admin)
        # Pass cohort_id so module release is cohort-aware
        cohort_id = enrollment.application_window_id if for_student else None
        course_data = course.to_dict(include_modules=True, for_student=for_student, cohort_id=cohort_id)
        course_data['enrollment_id'] = enrollment.id
        # Live published-course progress (never the cached enrollment flag) —
        # keeps the "Course Completed!" badge in step with the certificate
        # surfaces, which always recompute completion from content.
        from ..services.enrollment_progress_service import EnrollmentProgressService
        live = EnrollmentProgressService.live_completion(enrollment)
        course_data['progress'] = round(live['progress'] * 100, 1)
        course_data['course_completed'] = live['is_complete']
        course_data['enrollment_date'] = enrollment.enrollment_date.isoformat()
        course_data['completed_at'] = enrollment.completed_at.isoformat() if enrollment.completed_at else None
        # Cohort fields
        course_data['cohort_label'] = enrollment.cohort_label
        course_data['cohort_start_date'] = enrollment.cohort_start_date.isoformat() if enrollment.cohort_start_date else None
        course_data['cohort_end_date'] = enrollment.cohort_end_date.isoformat() if enrollment.cohort_end_date else None
        course_data['migrated_from_window_id'] = enrollment.migrated_from_window_id

        # Cohort-level payment/access details (the single source of truth)
        from ..services.waitlist_service import WaitlistService
        cohort_payment_info = WaitlistService.get_enrollment_cohort_payment_info(enrollment)
        course_data.update(cohort_payment_info)
        
        # Add module progress
        for module in course_data['modules']:
            module_lessons = Lesson.query.filter_by(module_id=module['id']).all()
            completed_lessons = LessonCompletion.query.filter_by(
                student_id=current_user_id
            ).join(Lesson).filter(Lesson.module_id == module['id']).count()
            
            module['total_lessons'] = len(module_lessons)
            module['completed_lessons'] = completed_lessons
            module['progress'] = (completed_lessons / len(module_lessons) * 100) if module_lessons else 0
        
        courses.append(course_data)
    
    return jsonify(courses), 200

@student_bp.route("/learning/<int:course_id>/progress", methods=["GET"])
@student_required
def get_course_progress(course_id):
    """Get detailed progress for a specific course"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    
    # Check enrollment
    enrollment = Enrollment.query.filter_by(
        student_id=current_user_id, 
        course_id=course_id
    ).first()
    
    if not enrollment:
        return jsonify({"message": "Not enrolled in this course"}), 404
    
    course = Course.query.get_or_404(course_id)
    user_progress = UserProgress.query.filter_by(
        user_id=current_user_id, 
        course_id=course_id
    ).first()
    
    # Fresh, published-course progress (never the released-only subset)
    from ..services.enrollment_progress_service import EnrollmentProgressService
    counts = EnrollmentProgressService.get_progress_counts(
        current_user_id, course_id, enrollment
    )
    
    # Get completed lessons
    completed_lessons = LessonCompletion.query.filter_by(
        student_id=current_user_id,
        completed=True
    ).join(Lesson).join(Module).filter(Module.course_id == course_id).all()
    
    completed_lesson_ids = [cl.lesson_id for cl in completed_lessons]
    
    # Build progress data - only show published and released modules to students
    modules_progress = []
    
    # Get user for role checking
    user = User.query.get(current_user_id)
    is_instructor = user.role.name == 'instructor' and course.instructor_id == current_user_id
    is_admin = user.role.name == 'admin'
    
    if is_instructor or is_admin:
        # Instructors and admins see all modules
        modules_to_show = course.modules.order_by(Module.order)
    else:
        # Students: use cohort-aware release logic
        cohort_id = enrollment.application_window_id
        modules_to_show = course.get_released_modules(cohort_id=cohort_id)
    
    for module in modules_to_show:
        lessons_progress = []
        for lesson in module.lessons.order_by(Lesson.order):
            lesson_data = lesson.to_dict()
            lesson_data['completed'] = lesson.id in completed_lesson_ids
            lesson_data['completion_date'] = None
            
            # Find completion date
            for cl in completed_lessons:
                if cl.lesson_id == lesson.id:
                    lesson_data['completion_date'] = (
                        cl.completed_at.isoformat() if cl.completed_at else None
                    )
                    lesson_data['time_spent'] = cl.time_spent
                    break
            
            lessons_progress.append(lesson_data)
        
        module_data = module.to_dict()
        module_data['lessons'] = lessons_progress
        module_data['completed_lessons'] = sum(1 for l in lessons_progress if l['completed'])
        module_data['total_lessons'] = len(lessons_progress)
        module_data['progress'] = (module_data['completed_lessons'] / module_data['total_lessons'] * 100) if module_data['total_lessons'] > 0 else 0
        
        modules_progress.append(module_data)
    
    return jsonify({
        'course': course.to_dict(),
        'overall_progress': counts["progress"] * 100,
        'total_modules': counts["total_modules"],
        'completed_modules': counts["completed_modules"],
        'released_module_count': counts["released_modules"],
        'total_lessons': counts["total_lessons"],
        'completed_lessons': counts["completed_lessons"],
        'total_time_spent': user_progress.total_time_spent if user_progress else 0,
        'last_accessed': user_progress.last_accessed.isoformat() if user_progress else None,
        'current_lesson_id': user_progress.current_lesson_id if user_progress else None,
        'modules': modules_progress
    }), 200

# --- Lesson Progress Routes ---
@student_bp.route("/lessons/<int:lesson_id>/progress", methods=["POST"])
@student_required
def update_lesson_progress(lesson_id):
    """Update lesson progress without bypassing the authoritative completion service."""
    current_user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    
    lesson = Lesson.query.get_or_404(lesson_id)
    
    # Check if student is enrolled in the course
    enrollment = Enrollment.query.filter_by(
        student_id=current_user_id,
        course_id=lesson.module.course_id
    ).first()
    
    if not enrollment:
        return jsonify({"message": "Not enrolled in this course"}), 403
    
    access_blocked = _enforce_enrollment_access(enrollment)
    if access_blocked:
        return access_blocked
    
    blocked = _enforce_module_release_access(lesson, enrollment)
    if blocked:
        return blocked
    
    # Find or create lesson completion record
    lesson_completion = LessonCompletion.query.filter_by(
        student_id=current_user_id,
        lesson_id=lesson_id
    ).first()
    
    if not lesson_completion:
        # Race-safe create: concurrent first saves for the same (student,
        # lesson) would collide on the unique constraint. Savepoint + re-query.
        try:
            with db.session.begin_nested():
                lesson_completion = LessonCompletion(
                    student_id=current_user_id,
                    lesson_id=lesson_id,
                    completed=False
                )
                db.session.add(lesson_completion)
                db.session.flush()
        except IntegrityError:
            lesson_completion = LessonCompletion.query.filter_by(
                student_id=current_user_id,
                lesson_id=lesson_id
            ).first()
    
    # Update progress fields - NEVER allow regression (only increase, never decrease)
    # All numeric inputs are validated/clamped before touching the model so a
    # malformed or malicious payload cannot store NaN, negatives or >100.
    reading_or_engagement_updated = False
    video_progress_changed = False
    if 'reading_progress' in data:
        new_reading = _coerce_float(data['reading_progress'], lo=0.0, hi=100.0)
        if new_reading is not None:
            old_reading = lesson_completion.reading_progress or 0.0
            if new_reading > old_reading:
                lesson_completion.reading_progress = new_reading
                reading_or_engagement_updated = True
    if 'scroll_progress' in data:
        new_scroll = _coerce_float(data['scroll_progress'], lo=0.0, hi=100.0)
        if new_scroll is not None:
            lesson_completion.scroll_progress = max(lesson_completion.scroll_progress or 0.0, new_scroll)
    if 'time_spent' in data:
        try:
            new_time = int(data['time_spent'])
            if new_time >= 0:
                lesson_completion.time_spent = max(lesson_completion.time_spent or 0, new_time)
        except (TypeError, ValueError):
            pass

    # Enhanced video tracking fields (validated; resume position is never
    # clobbered back to zero by a mount-time report) plus mixed-content
    # per-index coverage merged monotonically (per-key max). Runs BEFORE the
    # engagement floor and completion derivation so both see the latest data.
    if _apply_video_evidence(lesson, lesson_completion, data):
        video_progress_changed = True

    if 'playback_speed' in data:
        speed = _coerce_float(data['playback_speed'], lo=0.25, hi=4.0)
        if speed is not None:
            lesson_completion.playback_speed = speed

    if 'engagement_score' in data:
        client_engagement = _coerce_float(data['engagement_score'], lo=0.0, hi=100.0)
        if client_engagement is not None:
            floor = _engagement_floor_from_evidence(
                lesson_completion.video_progress,
                lesson_completion.scroll_progress,
                lesson_completion.time_spent,
            ) if (lesson_completion.video_progress or 0.0) > 0 else 0.0
            old_engagement = lesson_completion.engagement_score or 0.0
            new_engagement = max(old_engagement, client_engagement, floor)
            if new_engagement > old_engagement:
                lesson_completion.engagement_score = new_engagement
                reading_or_engagement_updated = True
    elif video_progress_changed:
        # Client sent no engagement score but new video evidence arrived:
        # still lift engagement to the validated floor so watching a video
        # without scrolling cannot stall engagement at zero.
        floor = _engagement_floor_from_evidence(
            lesson_completion.video_progress,
            lesson_completion.scroll_progress,
            lesson_completion.time_spent,
        )
        old_engagement = lesson_completion.engagement_score or 0.0
        if floor > old_engagement:
            lesson_completion.engagement_score = floor
            reading_or_engagement_updated = True
    
    # Update timestamps
    lesson_completion.updated_at = now_local()
    if data.get('auto_saved'):
        lesson_completion.last_accessed = now_local()
    
    # Calculate the live score for the response. Completion is handled by the
    # dedicated endpoint below, which checks quiz/assignment and reading
    # requirements as well as the overall score. Auto-completing here used to
    # mark lessons complete before those requirements were checked.
    lesson_score = lesson_completion.calculate_lesson_score()
    auto_completed = False
    next_lesson_unlocked = False
    next_lesson_info = None
    
    # Update lesson component scores if reading/engagement changed
    if reading_or_engagement_updated:
        try:
            from ..services.lesson_completion_service import LessonCompletionService
            
            # Update stored lesson scores when reading/engagement changes
            lesson_completion.updated_at = now_local()
            db.session.commit()  # Commit first to save the progress updates
            
            # Now update the component scores
            score_updated = LessonCompletionService.update_lesson_score_after_reading_engagement(
                current_user_id, lesson_id
            )
            
            if score_updated:
                current_app.logger.info(
                    f"✅ Lesson scores updated after reading/engagement change - Student: {current_user_id}, "
                    f"Lesson: {lesson_id}"
                )
                
        except Exception as e:
            current_app.logger.warning(f"❌ Error updating lesson scores after reading/engagement: {str(e)}")
    
    # Heartbeat: record that this student actively engaged with content so the
    # inactivity/account-deletion system can see real study activity.
    active_user = User.query.get(current_user_id)
    if active_user:
        active_user.update_last_activity()

    # Persist the learner's current position independently of completion. This
    # lets the learning page resume an unfinished lesson after a refresh or a
    # different device instead of defaulting to the first lesson.
    user_progress = UserProgress.query.filter_by(
        user_id=current_user_id,
        course_id=lesson.module.course_id
    ).first()
    if not user_progress:
        user_progress = UserProgress(
            user_id=current_user_id,
            course_id=lesson.module.course_id,
        )
        db.session.add(user_progress)
    user_progress.current_lesson_id = lesson_id
    user_progress.last_accessed = now_local()
    
    try:
        db.session.commit()
        
        # Refresh lesson completion to ensure we return fresh data
        db.session.refresh(lesson_completion)
        
        # Get enhanced score breakdown with component scores
        try:
            from ..services.lesson_completion_service import LessonCompletionService
            score_breakdown = LessonCompletionService.get_lesson_score_breakdown(current_user_id, lesson_id)
            lesson_score = score_breakdown['lesson_score']
        except Exception as e:
            # Fallback to old calculation if service fails
            current_app.logger.warning(f"Error getting score breakdown: {str(e)}")
            lesson_score = lesson_completion.calculate_lesson_score()
            score_breakdown = None
        
        response_data = {
            "message": "Lesson progress updated successfully",
            "progress": {
                "reading_progress": lesson_completion.reading_progress,
                "engagement_score": lesson_completion.engagement_score,
                "scroll_progress": lesson_completion.scroll_progress,
                "time_spent": lesson_completion.time_spent,
                "video_progress": lesson_completion.video_progress or 0,
                "video_current_time": lesson_completion.video_current_time or 0,
                "video_duration": lesson_completion.video_duration or 0,
                "video_completed": bool(lesson_completion.video_completed),
                "video_watch_count": lesson_completion.video_watch_count or 0,
                "mixed_video_progress": lesson_completion.mixed_video_progress or "{}",
                "lesson_score": lesson_score,
                "completed": lesson_completion.completed,
                "last_updated": lesson_completion.updated_at.isoformat()
            },
            "auto_completed": auto_completed,
            "completion_threshold": 80.0
        }
        
        # Add component score breakdown if available
        if score_breakdown:
            response_data["score_breakdown"] = {
                "reading_component": score_breakdown['reading_component'],
                "engagement_component": score_breakdown['engagement_component'],
                "quiz_component": score_breakdown['quiz_component'],
                "assignment_component": score_breakdown['assignment_component'],
                "has_quiz": score_breakdown['has_quiz'],
                "has_assignment": score_breakdown['has_assignment'],
                "score_last_updated": score_breakdown.get('score_last_updated')
            }
        
        if auto_completed:
            response_data["completion_message"] = f"🎉 Lesson auto-completed! Score: {lesson_score:.1f}%"
            current_app.logger.info(f"✅ Lesson {lesson_id} auto-completed with score {lesson_score:.1f}%")
        
        if next_lesson_unlocked and next_lesson_info:
            response_data["next_lesson_unlocked"] = True
            response_data["next_lesson"] = next_lesson_info
        
        return jsonify(response_data), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": f"Failed to update progress: {str(e)}"}), 500


def _unlock_next_lesson(current_lesson, student_id, enrollment_id):
    """
    Unlock the next lesson after completing the current one.
    Returns info about the next lesson if unlocked, None otherwise.
    """
    module = current_lesson.module
    
    # Get all lessons in the current module ordered by their position
    module_lessons = Lesson.query.filter_by(module_id=module.id).order_by(Lesson.order).all()
    
    # Find the current lesson's index
    current_index = None
    for i, lesson in enumerate(module_lessons):
        if lesson.id == current_lesson.id:
            current_index = i
            break
    
    if current_index is None:
        return None
    
    # Check if there's a next lesson in the same module
    if current_index < len(module_lessons) - 1:
        next_lesson = module_lessons[current_index + 1]
        return {
            "id": next_lesson.id,
            "title": next_lesson.title,
            "module_id": module.id,
            "module_title": module.title,
            "same_module": True
        }
    
    # If this was the last lesson in the module, check for next module
    course = module.course
    next_module = Module.query.filter(
        Module.course_id == course.id,
        Module.order > module.order
    ).order_by(Module.order).first()
    
    if next_module:
        # Get first lesson of next module
        first_lesson = Lesson.query.filter_by(module_id=next_module.id).order_by(Lesson.order).first()
        if first_lesson:
            return {
                "id": first_lesson.id,
                "title": first_lesson.title,
                "module_id": next_module.id,
                "module_title": next_module.title,
                "same_module": False,
                "new_module": True
            }
    
    # No more lessons
    return None

@student_bp.route("/lessons/<int:lesson_id>/progress", methods=["GET"])
@student_required
def get_lesson_progress(lesson_id):
    """Get lesson reading progress with dynamic score breakdown"""
    current_user_id = int(get_jwt_identity())
    
    lesson = Lesson.query.get_or_404(lesson_id)
    
    # Check if student is enrolled in the course
    enrollment = Enrollment.query.filter_by(
        student_id=current_user_id,
        course_id=lesson.module.course_id
    ).first()
    
    if not enrollment:
        return jsonify({"message": "Not enrolled in this course"}), 403
    
    blocked = _enforce_module_release_access(lesson, enrollment)
    if blocked:
        return blocked
    
    # Check if lesson has quiz or assignment for score calculation
    from ..models.course_models import Quiz, Assignment
    has_quiz = Quiz.query.filter_by(lesson_id=lesson_id, is_published=True).first() is not None
    has_assignment = Assignment.query.filter_by(lesson_id=lesson_id, is_published=True).first() is not None
    
    # Get lesson completion record
    lesson_completion = LessonCompletion.query.filter_by(
        student_id=current_user_id,
        lesson_id=lesson_id
    ).first()
    
    # Refresh to get latest data from database
    if lesson_completion:
        db.session.refresh(lesson_completion)
        current_app.logger.info(f"📚 GET lesson progress: lesson_id={lesson_id}, completed={lesson_completion.completed}, reading_progress={lesson_completion.reading_progress}, engagement_score={lesson_completion.engagement_score}")
        score_breakdown = lesson_completion.get_score_breakdown()
        return jsonify({
            "lesson_id": lesson_id,
            "progress": {
                "reading_progress": lesson_completion.reading_progress or 0,
                "engagement_score": lesson_completion.engagement_score or 0,
                "scroll_progress": lesson_completion.scroll_progress or 0,
                "time_spent": lesson_completion.time_spent or 0,
                "video_progress": lesson_completion.video_progress or 0,
                "video_current_time": lesson_completion.video_current_time or 0,
                "video_duration": lesson_completion.video_duration or 0,
                "video_completed": bool(lesson_completion.video_completed),
                "mixed_video_progress": lesson_completion.mixed_video_progress or '{}',
                "completed": lesson_completion.completed,
                "last_updated": lesson_completion.updated_at.isoformat() if lesson_completion.updated_at else None,
                "lesson_score": score_breakdown['total_score'],
                "score_breakdown": score_breakdown,
                "has_quiz": has_quiz,
                "has_assignment": has_assignment
            }
        }), 200
    else:
        return jsonify({
            "lesson_id": lesson_id,
            "progress": {
                "reading_progress": 0,
                "engagement_score": 0,
                "scroll_progress": 0,
                "time_spent": 0,
                "video_progress": 0,
                "video_current_time": 0,
                "video_duration": 0,
                "video_completed": False,
                "completed": False,
                "last_updated": None,
                "lesson_score": 0,
                "score_breakdown": {
                    'scores': {'reading': 0, 'engagement': 0, 'quiz': 0, 'assignment': 0},
                    'weights': {'reading': 50 if not has_quiz and not has_assignment else 25, 
                               'engagement': 50 if not has_quiz and not has_assignment else 25, 
                               'quiz': 30 if has_quiz and not has_assignment else (25 if has_quiz else 0), 
                               'assignment': 30 if has_assignment and not has_quiz else (25 if has_assignment else 0)},
                    'has_quiz': has_quiz,
                    'has_assignment': has_assignment,
                    'total_score': 0
                },
                "has_quiz": has_quiz,
                "has_assignment": has_assignment
            }
        }), 200

# --- Lesson Completion Routes ---
@student_bp.route("/lessons/<int:lesson_id>/complete", methods=["POST"])
@student_required
def complete_lesson(lesson_id):
    """Mark a lesson as completed with enhanced requirement checking"""
    current_user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    
    lesson = Lesson.query.get_or_404(lesson_id)
    
    # Check if student is enrolled in the course
    enrollment = Enrollment.query.filter_by(
        student_id=current_user_id,
        course_id=lesson.module.course_id
    ).first()
    
    if not enrollment:
        return jsonify({"message": "Not enrolled in this course"}), 403
    
    access_blocked = _enforce_enrollment_access(enrollment)
    if access_blocked:
        return access_blocked
    
    blocked = _enforce_module_release_access(lesson, enrollment)
    if blocked:
        return blocked
    
    # Update lesson progress first (reading, engagement, etc.)
    existing_completion = LessonCompletion.query.filter_by(
        student_id=current_user_id,
        lesson_id=lesson_id
    ).first()
    
    if not existing_completion:
        # Create new completion record (race-safe: unique student+lesson)
        try:
            with db.session.begin_nested():
                existing_completion = LessonCompletion(
                    student_id=current_user_id,
                    lesson_id=lesson_id,
                    completed=False,  # Don't mark as complete yet
                    reading_progress=_coerce_float(data.get('reading_progress'), lo=0.0, hi=100.0) or 0.0,
                    engagement_score=_coerce_float(data.get('engagement_score'), lo=0.0, hi=100.0) or 0.0,
                    scroll_progress=_coerce_float(data.get('scroll_progress'), lo=0.0, hi=100.0) or 0.0,
                    time_spent=int(_coerce_float(data.get('time_spent'), lo=0.0) or 0),
                    completed_at=None,  # Will be set when actually completed
                    updated_at=now_local(),
                    last_accessed=now_local()
                )
                db.session.add(existing_completion)
                db.session.flush()
        except IntegrityError:
            existing_completion = LessonCompletion.query.filter_by(
                student_id=current_user_id,
                lesson_id=lesson_id
            ).first()
    else:
        # Update existing completion with better scores only
        updated = False

        new_reading = _coerce_float(data.get('reading_progress'), lo=0.0, hi=100.0)
        if new_reading is not None and new_reading > (existing_completion.reading_progress or 0):
            existing_completion.reading_progress = new_reading
            updated = True
        new_engagement = _coerce_float(data.get('engagement_score'), lo=0.0, hi=100.0)
        if new_engagement is not None and new_engagement > (existing_completion.engagement_score or 0):
            existing_completion.engagement_score = new_engagement
            updated = True
        new_scroll = _coerce_float(data.get('scroll_progress'), lo=0.0, hi=100.0)
        if new_scroll is not None and new_scroll > (existing_completion.scroll_progress or 0):
            existing_completion.scroll_progress = new_scroll
            updated = True
        try:
            new_time_spent = int(data.get('time_spent') or 0)
        except (TypeError, ValueError):
            new_time_spent = 0
        if new_time_spent > (existing_completion.time_spent or 0):
            existing_completion.time_spent = new_time_spent
            updated = True

        # If engagement_score is 0 but lesson is completed, use reading_progress or default to 100
        if existing_completion.completed and (existing_completion.engagement_score or 0) == 0:
            existing_completion.engagement_score = existing_completion.reading_progress or 100.0
            updated = True

        if updated:
            existing_completion.updated_at = now_local()
        existing_completion.last_accessed = now_local()

    # Persist the video evidence carried by the completion request itself.
    # Completion used to ignore video_progress/mixed_video_progress, so a
    # learner who finished the video and completed before the next 10-second
    # autosave was rejected against stale (or missing) coverage.
    if existing_completion is not None and _apply_video_evidence(lesson, existing_completion, data):
        existing_completion.updated_at = now_local()
    if existing_completion is not None:
        existing_completion.last_accessed = now_local()
    
    try:
        # Commit progress updates first
        db.session.commit()
        
        # Now check if lesson can be completed using the enhanced service
        from ..services.lesson_completion_service import LessonCompletionService
        
        # Check requirements
        can_complete, reason, requirements = LessonCompletionService.check_lesson_completion_requirements(
            current_user_id, lesson_id
        )
        
        if can_complete:
            # Attempt completion
            success, message, completion_data = LessonCompletionService.attempt_lesson_completion(
                current_user_id, lesson_id
            )
            
            if success:
                # Update module score after successful completion
                from ..services.progression_service import ProgressionService
                module_progress = ModuleProgress.query.filter_by(
                    student_id=current_user_id,
                    module_id=lesson.module_id,
                    enrollment_id=enrollment.id
                ).first()
                
                if module_progress:
                    ProgressionService._update_course_contribution_score(
                        current_user_id, lesson.module_id, enrollment.id
                    )
                
                # Update user progress
                user_progress = UserProgress.query.filter_by(
                    user_id=current_user_id,
                    course_id=lesson.module.course_id
                ).first()
                
                if not user_progress:
                    user_progress = UserProgress(
                        user_id=current_user_id,
                        course_id=lesson.module.course_id,
                        total_time_spent=max(0, int(_coerce_float(data.get('time_spent'), lo=0.0) or 0)),
                    )
                    db.session.add(user_progress)
                else:
                    try:
                        user_progress.total_time_spent += max(0, int(_coerce_float(data.get('time_spent'), lo=0.0) or 0))
                    except (TypeError, ValueError):
                        pass
                    user_progress.last_accessed = now_local()

                user_progress.current_lesson_id = lesson_id
                user_progress.last_accessed = now_local()
                
                # Calculate overall course progress against the FULL published
                # course (never the released subset, never draft modules).
                from ..services.enrollment_progress_service import EnrollmentProgressService
                counts = EnrollmentProgressService.get_progress_counts(
                    current_user_id, lesson.module.course_id, enrollment
                )

                total_lessons = counts["total_lessons"]
                completed_lessons = counts["completed_lessons"]
                progress_percentage = counts["progress"]

                # Update enrollment progress (handles completion / reopen)
                EnrollmentProgressService.sync_enrollment(enrollment, commit=False)
                enrollment.progress = progress_percentage

                user_progress.completion_percentage = progress_percentage * 100
                
                db.session.commit()
                
                # Trigger achievements after successful lesson completion
                try:
                    from ..services.achievement_service import AchievementService
                    
                    event_data = {
                        'lesson_id': lesson_id,
                        'course_id': lesson.module.course_id,
                        'module_id': lesson.module_id,
                        'time_spent': data.get('time_spent', 0),
                        'engagement_score': data.get('engagement_score', 75.0),
                        'reading_progress': data.get('reading_progress', 100.0),
                        'scroll_progress': data.get('scroll_progress', 100.0),
                        'completed_lessons': completed_lessons,
                        'total_lessons': total_lessons,
                        'course_progress': progress_percentage,
                        'lesson_title': lesson.title,
                        'lesson_score': completion_data.get('final_score', 0)
                    }
                    
                    new_achievements = AchievementService.check_and_award_achievements(
                        current_user_id, 'lesson_complete', event_data
                    )
                    new_achievements_payload = [
                        ach.to_dict() if hasattr(ach, 'to_dict') else ach
                        for ach in new_achievements
                    ]
                    
                    # Update learning streak
                    streak_current, streak_milestones = AchievementService.update_learning_streak(current_user_id)
                    
                    return jsonify({
                        "message": message,
                        "completed": True,
                        "completion": completion_data.get('completion', {}),
                        "final_score": completion_data.get('final_score', 0),
                        "requirements": requirements,
                        "new_achievements": new_achievements_payload,
                        "learning_streak": {
                            "current_streak": streak_current,
                            "new_milestones": streak_milestones,
                        } if streak_current is not None else None
                    }), 200
                    
                except Exception as e:
                    current_app.logger.warning(f"Achievement processing failed: {str(e)}")
                    return jsonify({
                        "message": message,
                        "completed": True,
                        "completion": completion_data.get('completion', {}),
                        "final_score": completion_data.get('final_score', 0),
                        "requirements": requirements
                    }), 200
            else:
                return jsonify({
                    "message": message,
                    "completed": False,
                    "requirements": requirements
                }), 400
        else:
            # Requirements not met - return detailed requirements
            return jsonify({
                "message": reason,
                "completed": False,
                "requirements": requirements,
                "progress_saved": True,
                "current_scores": {
                    "reading_progress": existing_completion.reading_progress or 0,
                    "engagement_score": existing_completion.engagement_score or 0,
                    "lesson_score": existing_completion.calculate_lesson_score()
                }
            }), 202  # 202 Accepted - progress saved but not complete
            
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Lesson completion error: {str(e)}")
        return jsonify({"message": f"Failed to complete lesson: {str(e)}"}), 500
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error completing lesson", "error": str(e)}), 500

# --- Enhanced Lesson Completion Status Route ---
@student_bp.route("/lessons/<int:lesson_id>/completion-status", methods=["GET"])
@student_required
def get_lesson_completion_status(lesson_id):
    """Get detailed completion status and requirements for a lesson"""
    current_user_id = int(get_jwt_identity())
    
    try:
        from ..services.lesson_completion_service import LessonCompletionService
        
        status = LessonCompletionService.get_lesson_completion_status(
            current_user_id, lesson_id
        )
        
        return jsonify({
            "lesson_id": lesson_id,
            "status": status
        }), 200
        
    except Exception as e:
        current_app.logger.error(f"Error getting lesson completion status: {str(e)}")
        return jsonify({"message": f"Error getting status: {str(e)}"}), 500

# --- Student Notes Routes ---
@student_bp.route("/notes", methods=["GET"])
@student_required
def get_student_notes():
    """Get all notes by the student"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    lesson_id = request.args.get('lesson_id', type=int)
    
    query = StudentNote.query.filter_by(student_id=current_user_id)
    
    if lesson_id:
        query = query.filter_by(lesson_id=lesson_id)
    
    notes = query.order_by(StudentNote.updated_at.desc()).all()
    return jsonify([note.to_dict() for note in notes]), 200

@student_bp.route("/notes", methods=["POST"])
@student_required
def create_note():
    """Create a new note"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    data = request.get_json()
    
    try:
        note = StudentNote(
            student_id=current_user_id,
            lesson_id=data['lesson_id'],
            content=data['content']
        )
        db.session.add(note)
        db.session.commit()
        
        return jsonify(note.to_dict()), 201
    except KeyError as e:
        return jsonify({"message": f"Missing field: {e}"}), 400
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error creating note", "error": str(e)}), 500

@student_bp.route("/notes/<int:note_id>", methods=["PUT"])
@student_required
def update_note(note_id):
    """Update a note"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    data = request.get_json()
    
    note = StudentNote.query.filter_by(
        id=note_id, 
        student_id=current_user_id
    ).first_or_404()
    
    try:
        note.content = data.get('content', note.content)
        note.updated_at = now_local()
        db.session.commit()
        
        return jsonify(note.to_dict()), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error updating note", "error": str(e)}), 500

@student_bp.route("/notes/<int:note_id>", methods=["DELETE"])
@student_required
def delete_note(note_id):
    """Delete a note"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    
    note = StudentNote.query.filter_by(
        id=note_id, 
        student_id=current_user_id
    ).first_or_404()
    
    try:
        db.session.delete(note)
        db.session.commit()
        return jsonify({"message": "Note deleted successfully"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error deleting note", "error": str(e)}), 500

# --- Bookmarks Routes ---
@student_bp.route("/bookmarks", methods=["GET"])
@student_required
def get_bookmarks():
    """Get all bookmarked courses"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    
    bookmarks = StudentBookmark.query.filter_by(student_id=current_user_id).all()
    return jsonify([bookmark.to_dict() for bookmark in bookmarks]), 200

@student_bp.route("/bookmarks", methods=["POST"])
@student_required
def add_bookmark():
    """Add a course to bookmarks"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    data = request.get_json()
    
    course_id = data.get('course_id')
    if not course_id:
        return jsonify({"message": "course_id is required"}), 400
    
    # Check if course exists
    course = Course.query.get_or_404(course_id)
    
    # Check if already bookmarked
    existing = StudentBookmark.query.filter_by(
        student_id=current_user_id,
        course_id=course_id
    ).first()
    
    if existing:
        return jsonify({"message": "Course already bookmarked"}), 400
    
    try:
        bookmark = StudentBookmark(
            student_id=current_user_id,
            course_id=course_id
        )
        db.session.add(bookmark)
        db.session.commit()
        
        return jsonify(bookmark.to_dict()), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error adding bookmark", "error": str(e)}), 500

@student_bp.route("/bookmarks/<int:course_id>", methods=["DELETE"])
@student_required
def remove_bookmark(course_id):
    """Remove a course from bookmarks"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    
    bookmark = StudentBookmark.query.filter_by(
        student_id=current_user_id,
        course_id=course_id
    ).first_or_404()
    
    try:
        db.session.delete(bookmark)
        db.session.commit()
        return jsonify({"message": "Bookmark removed successfully"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error removing bookmark", "error": str(e)}), 500

# --- Lesson Bookmark Routes ---
@student_bp.route("/bookmarks/lessons", methods=["GET"])
@student_required
def get_lesson_bookmarks():
    """Get lesson bookmarks, optionally filtered to one lesson."""
    current_user_id = int(get_jwt_identity())
    lesson_id = request.args.get('lesson_id', type=int)
    query = StudentLessonBookmark.query.filter_by(student_id=current_user_id)
    if lesson_id:
        query = query.filter_by(lesson_id=lesson_id)
    bookmarks = query.order_by(StudentLessonBookmark.created_at.desc()).all()
    return jsonify([bookmark.to_dict() for bookmark in bookmarks]), 200

@student_bp.route("/bookmarks/lessons", methods=["POST"])
@student_required
def add_lesson_bookmark():
    """Create a bookmark for one lesson."""
    current_user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    lesson_id = data.get('lesson_id')
    if not lesson_id:
        return jsonify({"message": "lesson_id is required"}), 400

    lesson = Lesson.query.get(lesson_id)
    if not lesson:
        return jsonify({"message": "Lesson not found"}), 404

    existing = StudentLessonBookmark.query.filter_by(
        student_id=current_user_id,
        lesson_id=lesson_id,
    ).first()
    if existing:
        return jsonify(existing.to_dict()), 200

    try:
        bookmark = StudentLessonBookmark(
            student_id=current_user_id,
            lesson_id=lesson_id,
        )
        db.session.add(bookmark)
        db.session.commit()
        return jsonify(bookmark.to_dict()), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error adding lesson bookmark", "error": str(e)}), 500

@student_bp.route("/bookmarks/lessons/<int:lesson_id>", methods=["DELETE"])
@student_required
def remove_lesson_bookmark(lesson_id):
    """Remove a bookmark for one lesson."""
    current_user_id = int(get_jwt_identity())
    bookmark = StudentLessonBookmark.query.filter_by(
        student_id=current_user_id,
        lesson_id=lesson_id,
    ).first()
    if not bookmark:
        return jsonify({"message": "Lesson bookmark not found"}), 404

    try:
        db.session.delete(bookmark)
        db.session.commit()
        return jsonify({"message": "Lesson bookmark removed successfully"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error removing lesson bookmark", "error": str(e)}), 500

# --- Achievements/Badges Routes ---
@student_bp.route("/achievements", methods=["GET"])
@student_required
def get_achievements():
    """Get all achievements/badges earned by student"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    
    user_badges = UserBadge.query.filter_by(user_id=current_user_id).all()
    achievements = [ub.to_dict() for ub in user_badges]
    
    # Also get available badges not yet earned
    earned_badge_ids = [ub.badge_id for ub in user_badges]
    available_badges = Badge.query.filter(
        Badge.is_active == True,
        ~Badge.id.in_(earned_badge_ids)
    ).all()
    
    return jsonify({
        'earned': achievements,
        'available': [badge.to_dict() for badge in available_badges]
    }), 200

# --- Announcements Routes ---
@student_bp.route("/announcements", methods=["GET"])
@student_required
def get_student_announcements():
    """Get all announcements from enrolled courses"""
    current_user_id = int(get_jwt_identity())
    
    try:
        # Get enrolled course IDs
        enrolled_course_ids = db.session.query(Enrollment.course_id).filter_by(
            student_id=current_user_id
        ).all()
        course_ids = [e.course_id for e in enrolled_course_ids]
        
        if not course_ids:
            return jsonify([]), 200
        
        # Get announcements from enrolled courses
        announcements = Announcement.query.filter(
            Announcement.course_id.in_(course_ids)
        ).order_by(Announcement.created_at.desc()).all()
        
        # Format announcements with course information
        announcements_data = []
        for announcement in announcements:
            ann_dict = announcement.to_dict()
            # Add course title for easier display
            ann_dict['course_title'] = announcement.course.title if announcement.course else "Unknown"
            announcements_data.append(ann_dict)
        
        return jsonify(announcements_data), 200
        
    except Exception as e:
        logger.error(f"Error fetching student announcements: {str(e)}")
        return jsonify({"message": "Failed to fetch announcements", "error": str(e)}), 500

# --- Assignments Routes ---
@student_bp.route("/assignments", methods=["GET"])
@student_required
def get_student_assignments():
    """Get all assignments for enrolled courses, filtered by cohort-released modules."""
    current_user_id = int(get_jwt_identity())

    # Get all active enrollments with cohort info
    enrollments = Enrollment.query.filter_by(student_id=current_user_id).all()
    if not enrollments:
        return jsonify([]), 200

    # Build a set of released module IDs per enrollment (respecting cohort release)
    released_module_ids = set()
    enrolled_course_ids = set()
    for enrollment in enrollments:
        enrolled_course_ids.add(enrollment.course_id)
        course = Course.query.get(enrollment.course_id)
        if not course:
            continue
        cohort_id = enrollment.application_window_id
        released_modules = course.get_released_modules(cohort_id=cohort_id)
        for mod in released_modules:
            released_module_ids.add(mod.id)

    # Query assignments that belong to released modules OR are course-level (no module)
    assignments = Assignment.query.filter(
        Assignment.course_id.in_(enrolled_course_ids),
        Assignment.is_published == True,
        db.or_(
            Assignment.module_id.in_(released_module_ids) if released_module_ids else db.false(),
            Assignment.module_id.is_(None)
        )
    ).order_by(Assignment.due_date.asc().nullslast()).all()

    include_rubric = request.args.get('include_rubric', 'false').lower() == 'true'
    assignments_data = []
    for assignment in assignments:
        assignment_data = assignment.to_dict()

        submission = AssignmentSubmission.query.filter_by(
            assignment_id=assignment.id,
            student_id=current_user_id
        ).first()

        assignment_data['submitted'] = submission is not None
        if submission:
            assignment_data['submission'] = submission.to_dict()

        assignment_data['submission_status'] = _build_assignment_submission_status(assignment, submission)
        assignment_data['course_title'] = assignment.course.title if assignment.course else 'Unknown Course'
        assignment_data['module_title'] = assignment.module.title if assignment.module else None
        assignment_data['module_id'] = assignment.module_id

        # Attach rubric data if requested
        if include_rubric:
            _attach_rubric_to_dict(assignment_data)

        assignments_data.append(assignment_data)

    return jsonify(assignments_data), 200

@student_bp.route("/assignments/<int:assignment_id>/submit", methods=["POST"])
@student_required
def submit_assignment(assignment_id):
    """Submit an assignment"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    data = request.get_json()
    
    assignment = Assignment.query.get_or_404(assignment_id)
    
    # Check if student is enrolled in the course
    enrollment = Enrollment.query.filter_by(
        student_id=current_user_id,
        course_id=assignment.course_id
    ).first()
    
    if not enrollment:
        return jsonify({"message": "Not enrolled in this course"}), 403
    
    # Check if already submitted
    existing = AssignmentSubmission.query.filter_by(
        assignment_id=assignment_id,
        student_id=current_user_id
    ).first()
    
    if existing:
        return jsonify({"message": "Assignment already submitted"}), 400
    
    try:
        submission = AssignmentSubmission(
            assignment_id=assignment_id,
            student_id=current_user_id,
            content=data.get('content'),
            file_url=data.get('file_url'),
            external_url=data.get('external_url')
        )
        db.session.add(submission)
        db.session.flush()

        from ..talent_passport.hooks import notify_talent_passport
        submit_marker = (submission.submitted_at.isoformat()
                         if submission.submitted_at else str(submission.id))
        notify_talent_passport(
            "assignment.submitted", current_user_id,
            "assignment_submission", submission.id,
            course_id=assignment.course_id,
            suffix=submit_marker,
        )

        db.session.commit()

        # Every assignment submission is graded by AAGE; spreadsheet files use
        # the native spreadsheet specialist.
        aage_job = enqueue_for_submission(
            submission_type='assignment',
            submission_id=submission.id,
            student_id=current_user_id,
        )

        # Email the instructor that a new submission arrived (non-blocking)
        try:
            from ..utils.email_notifications import notify_instructor_of_submission
            notify_instructor_of_submission(
                submission,
                is_project=False,
                has_text=bool(data.get('content')),
            )
        except Exception as notif_err:
            logger.warning(f"Instructor submission notification failed (non-blocking): {notif_err}")

        payload = submission.to_dict()
        payload['aage_job_id'] = aage_job.id if aage_job else None
        return jsonify(payload), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error submitting assignment", "error": str(e)}), 500

# --- Student Profile/Settings Routes ---
@student_bp.route("/profile", methods=["GET"])
@student_required
def get_student_profile():
    """Get student profile with learning statistics"""
    current_user_id = int(get_jwt_identity())  # Convert string back to int
    user = User.query.get(current_user_id)
    
    # Get learning statistics
    total_enrollments = Enrollment.query.filter_by(student_id=current_user_id).count()
    completed_courses = Enrollment.query.filter_by(
        student_id=current_user_id
    ).filter(Enrollment.progress >= 1.0).count()
    
    total_time = db.session.query(db.func.sum(UserProgress.total_time_spent)).filter_by(
        user_id=current_user_id
    ).scalar() or 0
    
    badges_count = UserBadge.query.filter_by(user_id=current_user_id).count()
    
    profile_data = user.to_dict()
    profile_data['learning_stats'] = {
        'total_courses': total_enrollments,
        'completed_courses': completed_courses,
        'hours_spent': total_time // 3600,
        'badges_earned': badges_count
    }
    
    return jsonify(profile_data), 200

# --- Enhanced Progress and Analytics Routes ---
@student_bp.route("/progress/detailed", methods=["GET"])
@student_required
def get_detailed_progress():
    """Get comprehensive progress analytics including skills, trends, and weak areas"""
    current_user_id = int(get_jwt_identity())
    
    try:
        # Overall statistics
        enrollments = Enrollment.query.filter_by(student_id=current_user_id).all()
        completed_courses = [e for e in enrollments if e.progress >= 1.0]
        in_progress_courses = [e for e in enrollments if 0 < e.progress < 1.0]
        
        total_time = db.session.query(db.func.sum(UserProgress.total_time_spent)).filter_by(
            user_id=current_user_id
        ).scalar() or 0
        
        # Calculate average score across all courses
        avg_score = db.session.query(db.func.avg(Enrollment.grade)).filter_by(
            student_id=current_user_id
        ).filter(Enrollment.grade.isnot(None)).scalar() or 0
        
        # Get recent activities for streak calculation (mock for now)
        learning_streak = 7  # This would be calculated from actual activity logs
        
        # Skills progress (derived from course categories and progress)
        skills_data = []
        course_categories = {}
        for enrollment in enrollments:
            course = enrollment.course
            category = course.category or "General"
            if category not in course_categories:
                course_categories[category] = {
                    'courses': [],
                    'total_progress': 0,
                    'badges': 0
                }
            course_categories[category]['courses'].append(course.title)
            course_categories[category]['total_progress'] += enrollment.progress or 0
        
        skill_id = 1
        for category, data in course_categories.items():
            avg_progress = data['total_progress'] / len(data['courses']) if data['courses'] else 0
            current_level = min(int(avg_progress * 5), 5)  # Convert to 1-5 scale
            
            skills_data.append({
                'id': skill_id,
                'name': category,
                'category': 'Technical Skills',
                'currentLevel': current_level,
                'maxLevel': 5,
                'pointsEarned': int(avg_progress * 1000),
                'pointsRequired': 1000,
                'courses': data['courses'][:2],  # Show first 2 courses
                'badgesEarned': data['badges'],
                'lastActivity': datetime.now().isoformat()
            })
            skill_id += 1
        
        # Performance trends (mock data for last 7 days)
        performance_trends = []
        for i in range(7):
            date = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            date = date.replace(day=date.day - i)
            performance_trends.insert(0, {
                'date': date.isoformat(),
                'score': min(85 + (i * 2), 95),  # Mock increasing trend
                'hoursStudied': 6 + (i % 3),
                'lessonsCompleted': 3 + (i % 2)
            })
        
        # Weak areas (courses with low scores) — derived from enrollment-scoped
        # ModuleProgress (Enrollment has no grade column)
        weak_areas = []
        for enrollment in enrollments:
            avg_score = db.session.query(
                db.func.avg(ModuleProgress.cumulative_score)
            ).filter(
                ModuleProgress.enrollment_id == enrollment.id,
                ModuleProgress.status == 'completed'
            ).scalar()
            if avg_score is not None and avg_score < 80:
                weak_areas.append({
                    'topic': enrollment.course.title,
                    'score': int(avg_score),
                    'attempts': 1,
                    'recommendedResources': [
                        f"Review {enrollment.course.title} materials",
                        "Practice exercises for this topic"
                    ]
                })
        
        # Recent achievements (mock data)
        achievements = [
            {
                'id': 1,
                'title': 'Course Starter',
                'description': 'Enrolled in your first course',
                'icon': '🎯',
                'dateEarned': datetime.now().isoformat(),
                'rarity': 'common'
            },
            {
                'id': 2,
                'title': 'Dedicated Learner',
                'description': 'Studied for 7 consecutive days',
                'icon': '🔥',
                'dateEarned': datetime.now().isoformat(),
                'rarity': 'rare'
            }
        ]
        
        response_data = {
            'overallStats': {
                'totalHours': int(total_time // 3600),
                'coursesCompleted': len(completed_courses),
                'coursesInProgress': len(in_progress_courses),
                'averageScore': int(avg_score),
                'streak': learning_streak,
                'rank': 45,  # Mock rank
                'totalStudents': 1250  # Mock total students
            },
            'skills': skills_data,
            'performanceTrends': performance_trends,
            'weakAreas': weak_areas[:3],  # Limit to 3 weak areas
            'achievements': achievements,
            'weeklyGoals': {
                'hoursTarget': 15,
                'hoursCompleted': 12,
                'lessonsTarget': 10,
                'lessonsCompleted': 8
            }
        }
        
        return jsonify(response_data), 200
        
    except Exception as e:
        return jsonify({"message": "Error fetching detailed progress", "error": str(e)}), 500

@student_bp.route("/courses/browse", methods=["GET"])
@student_required  
def browse_courses():
    """Get all available courses with enrollment status and pricing info"""
    current_user_id = int(get_jwt_identity())
    
    try:
        print(f"[DEBUG] Browse courses called by user: {current_user_id}")
        
        # Get query parameters for filtering
        category = request.args.get('category', 'all')
        level = request.args.get('level', 'all')
        price_filter = request.args.get('price', 'all')
        search = request.args.get('search', '')
        
        print(f"[DEBUG] Filters: category={category}, level={level}, price={price_filter}, search={search}")
        
        # Base query - only published courses
        query = Course.query.filter(Course.is_published == True)
        
        # Apply search filter if provided
        if search:
            query = query.filter(
                or_(
                    Course.title.ilike(f'%{search}%'),
                    Course.description.ilike(f'%{search}%')
                )
            )
        
        courses = query.all()
        print(f"[DEBUG] Found {len(courses)} courses")
        
        # Get student's enrollments
        enrollments = {e.course_id: e for e in Enrollment.query.filter_by(student_id=current_user_id).all()}
        print(f"[DEBUG] User has {len(enrollments)} enrollments")
        
        courses_data = []
        for course in courses:
            print(f"[DEBUG] Processing course {course.id}: {course.title}")
            
            instructor = User.query.get(course.instructor_id)
            enrollment = enrollments.get(course.id)
            
            # Mock pricing and scholarship info (would come from course model in real implementation)
            is_free = course.id % 3 == 0  # Mock: every 3rd course is free
            is_scholarship = course.id % 4 == 0  # Mock: every 4th course requires scholarship
            price = 0 if is_free else (199 + (course.id * 50))
            
            # Derive category from target_audience or use default
            category = course.target_audience if course.target_audience else 'General'
            
            # Determine level based on course ID for now (mock)
            level_options = ['Beginner', 'Intermediate', 'Advanced']
            course_level = level_options[course.id % 3]
            
            # Apply level filtering
            if level and level.lower() != 'all' and course_level != level:
                print(f"[DEBUG] Skipping course {course.id} due to level filter")
                continue
            
            # Apply category filtering  
            if category and category.lower() != 'all' and category.lower() != category.lower():
                # For now, skip category filtering since we don't have proper categories
                pass
            
            course_data = {
                'id': course.id,
                'title': course.title,
                'description': course.description,
                'instructor': instructor.first_name + " " + instructor.last_name if instructor else "Unknown",
                'instructorAvatar': None,  # TODO: Add when user profile images are implemented
                'duration': course.estimated_duration or '8 weeks',
                'studentsCount': len(list(course.enrollments)) if course.enrollments else 0,
                'rating': 4.5 + (course.id % 10) * 0.05,  # Mock rating
                'reviewsCount': 200 + (course.id * 20),  # Mock reviews
                'price': price,
                'originalPrice': price + 100 if not is_free else None,
                'isScholarshipRequired': is_scholarship and not is_free,
                'isFree': is_free,
                'tags': ['Programming', 'Backend', 'Python'],  # Mock tags
                'level': course_level,
                'category': category,
                'thumbnail': None,  # TODO: Add when course images are implemented
                'isEnrolled': enrollment is not None,
                'prerequisites': ['Basic programming knowledge'] if course.id % 2 == 0 else [],
                'learningOutcomes': course.learning_objectives.split('\n') if course.learning_objectives else [
                    f'Master {course.title} concepts',
                    'Build real-world projects',
                    'Gain practical experience'
                ],
                'modules': course.modules.count() if course.modules else 0,
                'certificateAvailable': True,
            }
            
            print(f"[DEBUG] Course {course.id} data prepared")
            
            # Apply price filtering
            if price_filter == 'free' and not is_free:
                print(f"[DEBUG] Skipping course {course.id} due to price filter (free)")
                continue
            elif price_filter == 'paid' and (is_free or is_scholarship):
                print(f"[DEBUG] Skipping course {course.id} due to price filter (paid)")
                continue
            elif price_filter == 'scholarship' and not is_scholarship:
                print(f"[DEBUG] Skipping course {course.id} due to price filter (scholarship)")
                continue
                
            courses_data.append(course_data)
        
        print(f"[DEBUG] Returning {len(courses_data)} courses")
        return jsonify(courses_data), 200
        
    except Exception as e:
        print(f"[ERROR] Exception in browse_courses: {str(e)}")
        print(f"[ERROR] Exception type: {type(e)}")
        import traceback
        print(f"[ERROR] Traceback: {traceback.format_exc()}")
        return jsonify({"message": "Error browsing courses", "error": str(e)}), 500

@student_bp.route("/courses/<int:course_id>/enroll", methods=["POST"])
@student_required
def enroll_in_course(course_id):
    """Enroll student in a course"""
    current_user_id = int(get_jwt_identity())
    
    try:
        course = Course.query.get_or_404(course_id)
        
        # Check if already enrolled
        existing_enrollment = Enrollment.query.filter_by(
            student_id=current_user_id,
            course_id=course_id
        ).first()
        
        if existing_enrollment:
            return jsonify({"message": "Already enrolled in this course"}), 400
        
        # Create enrollment
        enrollment = Enrollment(
            student_id=current_user_id,
            course_id=course_id,
            enrollment_date=now_local(),
            progress=0.0
        )
        
        db.session.add(enrollment)
        db.session.commit()
        
        return jsonify({
            "message": "Successfully enrolled in course",
            "enrollment": enrollment.to_dict()
        }), 201
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error enrolling in course", "error": str(e)}), 500

@student_bp.route("/modules/<int:module_id>/complete", methods=["POST"])
@student_required
def complete_module(module_id):
    """Mark a module as completed and update progress"""
    current_user_id = int(get_jwt_identity())
    data = request.get_json()
    
    try:
        module = Module.query.get_or_404(module_id)
        
        # Check enrollment
        enrollment = Enrollment.query.filter_by(
            student_id=current_user_id,
            course_id=module.course_id
        ).first()
        
        if not enrollment:
            return jsonify({"message": "Not enrolled in this course"}), 403
        
        # Get or create progress record
        progress = UserProgress.query.filter_by(
            user_id=current_user_id,
            course_id=module.course_id
        ).first()
        
        if not progress:
            progress = UserProgress(
                user_id=current_user_id,
                course_id=module.course_id,
                total_time_spent=0,
                last_accessed=now_local()
            )
            db.session.add(progress)
        
        # Server-authoritative: score comes from stored ModuleProgress
        # (lesson quizzes, assignments, projects, final assessment) — never
        # from the client payload. Route through the same completion check
        # as the learning API so grades can't be forged here.
        from ..services.progression_service import ProgressionService
        passed, reason = ProgressionService.check_module_completion(
            student_id=current_user_id,
            module_id=module_id,
            enrollment_id=enrollment.id,
        )
        module_progress = ModuleProgress.query.filter_by(
            student_id=current_user_id,
            module_id=module_id,
            enrollment_id=enrollment.id,
        ).first()
        if module_progress and passed:
            module_progress.sync_scores_from_assessments()
        score = (module_progress.cumulative_score if module_progress else 0) or 0
        progress.last_accessed = now_local()

        # Progress / completion always derive from the published course.
        from ..services.enrollment_progress_service import EnrollmentProgressService
        counts = EnrollmentProgressService.sync_enrollment(enrollment, commit=False) or {}
        progress.completion_percentage = (counts.get("progress") or 0.0) * 100
        
        db.session.commit()
        
        return jsonify({
            "message": "Module progress updated",
            "progress": {
                'modules_completed': counts.get("completed_modules", 0),
                'total_modules': counts.get("total_modules", 0),
                'lessons_completed': counts.get("completed_lessons", 0),
                'total_lessons': counts.get("total_lessons", 0),
                'total_time_spent': progress.total_time_spent
            },
            "enrollment_progress": enrollment.progress,
            "passed": passed,
            "reason": reason,
            "score": score
        }), 200
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error updating module progress", "error": str(e)}), 500

@student_bp.route("/badges/check", methods=["POST"])
@student_required
def check_earned_badges():
    """Check for newly earned badges based on course progress"""
    current_user_id = int(get_jwt_identity())
    data = request.get_json()
    course_id = data.get('course_id')
    
    try:
        # Get current progress for the course
        enrollment = Enrollment.query.filter_by(
            student_id=current_user_id,
            course_id=course_id
        ).first()
        
        if not enrollment:
            return jsonify({"message": "Enrollment not found"}), 404
        
        # Get completed lessons count
        completed_lessons = LessonCompletion.query.filter_by(
            student_id=current_user_id,
            completed=True
        ).join(Lesson).filter(Lesson.module_id.in_(
            db.session.query(Module.id).filter_by(course_id=course_id)
        )).count()
        
        new_badges = []
        
        # Check for lesson completion badges (every 3 lessons)
        if completed_lessons > 0 and completed_lessons % 3 == 0:
            # Create or find the "3 Lessons Complete" badge
            badge_name = f"Completed {completed_lessons} Lessons"
            existing_badge = SkillBadge.query.filter_by(name=badge_name).first()
            
            if not existing_badge:
                # Create the badge if it doesn't exist
                lesson_badge = SkillBadge(
                    name=badge_name,
                    description=f"Successfully completed {completed_lessons} lessons in the course",
                    criteria=json.dumps({"lessons_completed": completed_lessons}),
                    category="learning_progress",
                    difficulty_level="beginner",
                    points_value=10
                )
                db.session.add(lesson_badge)
                db.session.flush()
                badge_id = lesson_badge.id
            else:
                badge_id = existing_badge.id
            
            # Check if student already has this badge
            existing_student_badge = StudentSkillBadge.query.filter_by(
                student_id=current_user_id,
                badge_id=badge_id
            ).first()
            
            if not existing_student_badge:
                # Award the badge
                student_badge = StudentSkillBadge(
                    student_id=current_user_id,
                    badge_id=badge_id,
                    course_id=course_id,
                    evidence_data=json.dumps({
                        "lessons_completed": completed_lessons,
                        "course_id": course_id,
                        "earned_date": datetime.utcnow().isoformat()
                    })
                )
                db.session.add(student_badge)
                
                new_badges.append({
                    "id": badge_id,
                    "name": badge_name,
                    "description": f"Successfully completed {completed_lessons} lessons in the course",
                    "earned_date": datetime.utcnow().isoformat()
                })
        
        db.session.commit()
        return jsonify({"newBadges": new_badges}), 200
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error checking badges", "error": str(e)}), 500

@student_bp.route("/certificates/generate", methods=["POST"])
@student_required
def generate_certificate():
    """Generate certificate for completed course.

    Thin compatibility wrapper around the canonical
    ``CertificateService.generate_certificate`` so every issuance path
    (student page, learning completion, admin) shares one eligibility rule
    (all published modules completed + overall score >= 70%) and one
    transactional create path.
    """
    current_user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    course_id = data.get('course_id')

    if not course_id:
        return jsonify({
            "success": False,
            "message": "course_id is required",
            "error_code": "BAD_REQUEST"
        }), 400

    try:
        from ..services.certificate_service import CertificateService

        success, message, payload = CertificateService.generate_certificate(
            current_user_id, course_id
        )

        if success:
            return jsonify({
                "success": True,
                "message": message,
                "created": payload.get("created", False),
                "certificate": payload
            }), 200

        response = {
            "success": False,
            "message": message,
        }
        if isinstance(payload, dict):
            if payload.get('error_code'):
                response["error_code"] = payload['error_code']
            if 'eligible' in payload:
                # Canonical flat eligibility payload for error UIs.
                requirements = dict(payload)
                requirements.pop('enrollment', None)
                requirements.pop('reason', None)
                response["requirements"] = requirements
                response["summary"] = payload.get('summary')
                response["next_steps"] = payload.get('next_steps')
            elif payload.get('error_code') == 'NOT_ENROLLED':
                return jsonify(response), 404

        return jsonify(response), 400

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error generating certificate for course {course_id}: {str(e)}", exc_info=True)
        return jsonify({
            "success": False,
            "message": "Error generating certificate",
            "error_code": "SERVER_ERROR"
        }), 500

@student_bp.route("/courses/<int:course_id>/detailed-progress", methods=["GET"])
@student_required
def get_detailed_course_progress(course_id):
    """Get detailed course progress including quizzes and assignments"""
    current_user_id = int(get_jwt_identity())
    
    try:
        from ..services.enrollment_progress_service import EnrollmentProgressService
        from ..config.scoring import CERTIFICATE_PASSING_SCORE
        
        course = Course.query.get_or_404(course_id)
        enrollment = Enrollment.get_canonical(current_user_id, course_id)
        
        # Published modules/lessons only — drafts must not affect student stats
        modules = EnrollmentProgressService.get_published_modules(course)
        
        total_lessons = 0
        completed_lessons = 0
        total_quizzes = 0
        completed_quizzes = 0
        total_assignments = 0
        completed_assignments = 0
        
        for module in modules:
            module_lessons = [
                lesson for lesson in module.lessons
                if getattr(lesson, 'is_published', True)
            ]
            total_lessons += len(module_lessons)
            
            for lesson in module_lessons:
                lesson_progress = LessonCompletion.query.filter_by(
                    student_id=current_user_id,
                    lesson_id=lesson.id,
                    completed=True
                ).first()
                if lesson_progress:
                    completed_lessons += 1
            
            lesson_ids = [lesson.id for lesson in module_lessons]
            if lesson_ids:
                total_quizzes += Quiz.query.filter(
                    Quiz.lesson_id.in_(lesson_ids),
                    Quiz.is_published == True  # noqa: E712
                ).count()
                total_assignments += Assignment.query.filter(
                    Assignment.lesson_id.in_(lesson_ids),
                    Assignment.is_published == True  # noqa: E712
                ).count()
        
        # Overall score from the authoritative weighted calculation
        # (mean over ALL published modules; unattempted = 0 — same formula
        # certificates and completion-state use).
        if enrollment:
            overall_score = float(enrollment.calculate_course_score() or 0.0)
        else:
            overall_score = 0.0
        
        return jsonify({
            "lessons_completed": completed_lessons,
            "total_lessons": total_lessons,
            "completed_quizzes": completed_quizzes,
            "total_quizzes": total_quizzes,
            "completed_assignments": completed_assignments,
            "total_assignments": total_assignments,
            "overall_score": overall_score,
            "certificate_passing_threshold": CERTIFICATE_PASSING_SCORE,
        }), 200
        
    except Exception as e:
        return jsonify({"message": "Error fetching course progress", "error": str(e)}), 500

@student_bp.route("/certificates", methods=["GET"])
@student_required
def get_certificates():
    """Get all certificates earned by the student"""
    current_user_id = int(get_jwt_identity())
    
    try:
        # Get completed courses
        completed_enrollments = Enrollment.query.filter_by(
            student_id=current_user_id
        ).filter(Enrollment.progress >= 1.0).all()
        
        certificates = []
        for enrollment in completed_enrollments:
            course = enrollment.course
            cert = Certificate.query.filter_by(enrollment_id=enrollment.id).first()
            certificates.append({
                'id': f"cert_{enrollment.id}",
                'course_title': course.title,
                'completion_date': enrollment.completed_at.isoformat()
                    if enrollment.completed_at else None,
                'final_grade': cert.overall_score if cert else None,
                'certificate_url': f"/certificates/{enrollment.id}",
                'skills_earned': [course.category] if course.category else ['General Programming'],
                'instructor': course.instructor.first_name + " " + course.instructor.last_name if course.instructor else "Unknown"
            })
        
        return jsonify(certificates), 200
        
    except Exception as e:
        return jsonify({"message": "Error fetching certificates", "error": str(e)}), 500

@student_bp.route("/goals", methods=["GET", "POST"])
@student_required
def manage_goals():
    """Get or set weekly learning goals"""
    current_user_id = int(get_jwt_identity())
    
    if request.method == "POST":
        data = request.get_json()
        
        try:
            # In a real implementation, this would be stored in a UserGoals table
            # For now, we'll return success with the provided goals
            goals = {
                'hours_target': data.get('hours_target', 15),
                'lessons_target': data.get('lessons_target', 10),
                'courses_target': data.get('courses_target', 1)
            }
            
            return jsonify({
                "message": "Goals updated successfully",
                "goals": goals
            }), 200
            
        except Exception as e:
            return jsonify({"message": "Error updating goals", "error": str(e)}), 500
    
    else:
        try:
            # Mock current goals and progress
            goals = {
                'hours_target': 15,
                'hours_completed': 12,
                'lessons_target': 10,
                'lessons_completed': 8,
                'courses_target': 1,
                'courses_completed': 0
            }
            
            return jsonify(goals), 200
            
        except Exception as e:
            return jsonify({"message": "Error fetching goals", "error": str(e)}), 500

# --- Assessment and Quiz Management Routes ---
@student_bp.route("/quizzes/<int:quiz_id>", methods=["GET"])
@student_required
def get_quiz(quiz_id):
    """Get quiz details and questions"""
    current_user_id = int(get_jwt_identity())
    
    try:
        quiz = Quiz.query.get_or_404(quiz_id)
        
        # Check if student is enrolled in the course
        enrollment = Enrollment.query.filter_by(
            student_id=current_user_id,
            course_id=quiz.course_id
        ).first()
        
        if not enrollment:
            return jsonify({"message": "Not enrolled in this course"}), 403
        
        # Get quiz attempts
        attempts = QuizAttempt.query.filter_by(
            user_id=current_user_id,
            quiz_id=quiz_id
        ).all()
        
        # Check if student is blocked from quiz due to security violation
        has_violation = any(
            getattr(a, 'security_violation', False) for a in attempts
        )
        
        # Get quiz questions with answers
        questions_list = []
        if quiz.questions:
            for q in quiz.questions.all():
                answers_list = []
                if q.answers:
                    for ans in q.answers.all():
                        answers_list.append({
                            'id': ans.id,
                            'text': ans.text,
                            'answer_text': ans.text,  # For compatibility
                            'question_id': ans.question_id
                        })
                
                questions_list.append({
                    'id': q.id,
                    'text': q.text,
                    'question_text': q.text,  # For compatibility
                    'question': q.text,  # For backward compatibility
                    'question_type': q.question_type,
                    'order': q.order,
                    'order_index': q.order,  # For compatibility
                    'points': q.points,
                    'explanation': q.explanation,
                    'answers': answers_list
                })
        
        # Get best attempt score
        best_score = None
        if attempts:
            valid_scores = [a.score_percentage for a in attempts if hasattr(a, 'score_percentage') and a.score_percentage is not None]
            if not valid_scores:
                valid_scores = [a.score for a in attempts if hasattr(a, 'score') and a.score is not None]
            best_score = max(valid_scores) if valid_scores else None
        
        quiz_data = {
            'id': quiz.id,
            'title': quiz.title,
            'description': quiz.description,
            'time_limit': quiz.time_limit,
            'passing_score': quiz.passing_score,
            'max_attempts': quiz.max_attempts if quiz.max_attempts else -1,
            'attempts_used': len(attempts),
            'best_score': best_score,
            'points_possible': quiz.points_possible,
            'shuffle_questions': quiz.shuffle_questions,
            'shuffle_answers': quiz.shuffle_answers,
            'show_correct_answers': quiz.show_correct_answers,
            'blocked_due_to_violation': has_violation,
            'questions': questions_list
        }
        
        return jsonify(quiz_data), 200
        
    except Exception as e:
        return jsonify({"message": "Error fetching quiz", "error": str(e)}), 500

@student_bp.route("/quizzes/<int:quiz_id>/report-violation", methods=["POST"])
@student_required
def report_quiz_violation(quiz_id):
    """Report a security violation during a quiz attempt and block all remaining attempts"""
    current_user_id = int(get_jwt_identity())
    data = request.get_json() or {}
    
    try:
        quiz = Quiz.query.get_or_404(quiz_id)
        violation_reason = data.get('reason', 'Security policy violation detected')
        violation_count = data.get('violation_count', 0)
        
        # Find the most recent in-progress or latest attempt
        latest_attempt = QuizAttempt.query.filter_by(
            user_id=current_user_id,
            quiz_id=quiz_id
        ).order_by(QuizAttempt.created_at.desc()).first()
        
        if latest_attempt:
            latest_attempt.security_violation = True
            latest_attempt.violation_reason = f"{violation_reason} (violations: {violation_count})"
            latest_attempt.end_time = now_local()
            # Mark score as 0 if not already graded
            if latest_attempt.score is None or latest_attempt.score_percentage is None:
                latest_attempt.score = 0
                latest_attempt.score_percentage = 0
        
        db.session.commit()
        
        logger.warning(
            f"⚠️ Security violation reported for user {current_user_id} on quiz {quiz_id}: "
            f"{violation_reason} (count: {violation_count})"
        )
        
        return jsonify({
            "message": "Security violation recorded. All remaining attempts have been blocked.",
            "blocked": True,
            "violation_reason": violation_reason
        }), 200
        
    except Exception as e:
        db.session.rollback()
        logger.error(f"Error reporting quiz violation: {str(e)}")
        return jsonify({"message": "Error reporting violation", "error": str(e)}), 500

@student_bp.route("/quizzes/<int:quiz_id>/submit", methods=["POST"])
@student_required
def submit_quiz(quiz_id):
    """Submit quiz answers and calculate score"""
    current_user_id = int(get_jwt_identity())
    data = request.get_json()
    
    try:
        quiz = Quiz.query.get_or_404(quiz_id)
        answers = data.get('answers', {})
        
        # Check enrollment
        enrollment = Enrollment.query.filter_by(
            student_id=current_user_id,
            course_id=quiz.course_id
        ).first()
        
        if not enrollment:
            return jsonify({"message": "Not enrolled in this course"}), 403
        
        # Check attempt limit
        existing_attempts_list = QuizAttempt.query.filter_by(
            user_id=current_user_id,
            quiz_id=quiz_id
        ).all()
        existing_attempts = len(existing_attempts_list)
        
        # Check if student is blocked due to a security violation
        has_violation = any(
            getattr(a, 'security_violation', False) for a in existing_attempts_list
        )
        is_violation_submission = data.get('security_violation', False)
        
        # Block new attempts if there's a prior violation (but allow the violation submission itself)
        if has_violation and not is_violation_submission:
            return jsonify({
                "message": "Your quiz attempts have been blocked due to a security violation. Please contact your instructor.",
                "blocked": True
            }), 403
        
        # Check if max attempts is set and exceeded (None or -1 means unlimited)
        if quiz.max_attempts and quiz.max_attempts > 0 and existing_attempts >= quiz.max_attempts:
            return jsonify({"message": "Maximum attempts exceeded"}), 400
        
        # Calculate score based on actual quiz questions
        total_points = 0
        earned_points = 0
        
        # Get all questions for this quiz
        questions = quiz.questions.all() if quiz.questions else []
        
        for question in questions:
            total_points += question.points
            
            # Get user's answer for this question
            user_answer = answers.get(str(question.id))
            if not user_answer:
                continue
            
            # Get correct answers for this question
            correct_answers = [ans for ans in question.answers.all() if ans.is_correct]
            
            if question.question_type == 'multiple_choice' or question.question_type == 'single_choice':
                # Check if user's answer matches a correct answer
                if any(str(ans.id) == str(user_answer) for ans in correct_answers):
                    earned_points += question.points
            elif question.question_type == 'true_false':
                # For true/false, check if answer matches 'true' or 'false'
                if correct_answers:
                    # Check if user_answer matches the correct answer's text (case-insensitive)
                    correct_value = correct_answers[0].text.lower()
                    if str(user_answer).lower() == correct_value or \
                       (str(user_answer).lower() == 'true' and correct_value in ['true', 't', 'yes', '1']) or \
                       (str(user_answer).lower() == 'false' and correct_value in ['false', 'f', 'no', '0']):
                        earned_points += question.points
            elif question.question_type in ['short_answer', 'essay']:
                # For text-based questions, award points if answer is provided
                # Note: These should be manually graded by instructor
                # For now, we'll award points for providing an answer
                if user_answer and str(user_answer).strip():
                    # Store for manual grading but award provisional points
                    # In production, these would need instructor review
                    earned_points += question.points
        
        score_percentage = (earned_points / total_points * 100) if total_points > 0 else 0
        
        # Create quiz attempt with attempt number
        attempt_number = existing_attempts + 1
        attempt = QuizAttempt(
            user_id=current_user_id,
            quiz_id=quiz_id,
            attempt_number=attempt_number,
            score=earned_points,
            score_percentage=score_percentage,
            start_time=now_local(),
            end_time=now_local(),
            security_violation=is_violation_submission,
            violation_reason=data.get('violation_reason') if is_violation_submission else None
        )
        
        db.session.add(attempt)
        db.session.flush()  # Get attempt ID
        
        # Store individual answers
        for question_id_str, answer_data in answers.items():
            user_answer = UserAnswer(
                quiz_attempt_id=attempt.id,
                question_id=int(question_id_str),
                answer_data={'selected_answer': answer_data}
            )
            db.session.add(user_answer)

        from ..talent_passport.hooks import notify_talent_passport
        quiz_marker = (attempt.end_time.isoformat()
                       if attempt.end_time else str(attempt.id))
        notify_talent_passport(
            "quiz.submitted", current_user_id,
            "quiz_attempt", attempt.id,
            course_id=quiz.course_id,
            suffix=quiz_marker,
        )
        
        db.session.commit()
        
        # ===== ENHANCED: Update module progress and lesson completion with quiz score =====
        # Get the module_id from either the quiz directly or via the lesson
        module_id = quiz.module_id
        lesson_id = quiz.lesson_id
        
        if not module_id and lesson_id:
            # Quiz is attached to a lesson, get module from lesson
            lesson = Lesson.query.get(lesson_id)
            if lesson:
                module_id = lesson.module_id
        
        if module_id:
            try:
                # Update module progress with the quiz score
                module_progress = ModuleProgress.query.filter_by(
                    student_id=current_user_id,
                    module_id=module_id,
                    enrollment_id=enrollment.id
                ).first()
                
                if not module_progress:
                    # Progress row may not exist yet (deep link / quiz-first
                    # flow) — create it so the grade is not silently dropped
                    from ..services.progression_service import ProgressionService
                    module_progress = ProgressionService._initialize_module_progress(
                        current_user_id, module_id, enrollment.id
                    )
                    db.session.flush()
                
                # Module-level final assessment (module_id set, lesson_id NULL)
                # belongs in final_assessment_score; lesson-linked quizzes feed
                # the quiz_score bucket. Best-attempt semantics for both.
                if quiz.lesson_id is None:
                    current_final = module_progress.final_assessment_score or 0.0
                    module_progress.final_assessment_score = max(current_final, score_percentage)
                else:
                    current_quiz_score = module_progress.quiz_score or 0.0
                    module_progress.quiz_score = max(current_quiz_score, score_percentage)
                module_progress.calculate_cumulative_score()
                db.session.commit()
                print(f"✅ Updated module {module_id} quiz/final score for student {current_user_id}")
            except Exception as mp_error:
                print(f"⚠️ Error updating module progress: {str(mp_error)}")
                # Don't fail the whole request, just log the error
        
        # Update lesson completion if this quiz is attached to a lesson
        if lesson_id:
            try:
                from ..services.lesson_completion_service import LessonCompletionService
                
                # Update lesson score after quiz completion
                score_updated = LessonCompletionService.update_lesson_score_after_grading(
                    current_user_id, lesson_id
                )
                
                if score_updated:
                    print(f"✅ Lesson completion score updated after quiz submission")
                
                # Check if lesson can now be completed
                can_complete, reason, requirements = LessonCompletionService.check_lesson_completion_requirements(
                    current_user_id, lesson_id
                )
                
                if can_complete:
                    # Get current lesson completion
                    lesson_completion = LessonCompletion.query.filter_by(
                        student_id=current_user_id,
                        lesson_id=lesson_id
                    ).first()
                    
                    if lesson_completion and not lesson_completion.completed:
                        # Auto-complete the lesson since all requirements are met
                        success, message, completion_data = LessonCompletionService.attempt_lesson_completion(
                            current_user_id, lesson_id
                        )
                        if success:
                            print(f"✅ Lesson {lesson_id} auto-completed for student {current_user_id} after quiz submission: {message}")
                
            except Exception as lc_error:
                print(f"⚠️ Error updating lesson completion after quiz: {str(lc_error)}")
                # Don't fail the whole request, just log the error
        # ===== END ENHANCED FIX =====
        
        # Calculate remaining attempts — 0 if violation, otherwise normal calculation
        if is_violation_submission:
            remaining = 0
        elif quiz.max_attempts and quiz.max_attempts > 0:
            remaining = quiz.max_attempts - attempt_number
        else:
            remaining = -1  # Unlimited
        
        return jsonify({
            "message": "Quiz submitted due to security violation. All remaining attempts are blocked." if is_violation_submission else "Quiz submitted successfully",
            "score": score_percentage,
            "passed": score_percentage >= quiz.passing_score,
            "attempt_number": attempt_number,
            "total_attempts": attempt_number,
            "remaining_attempts": remaining,
            "blocked_due_to_violation": is_violation_submission
        }), 200
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error submitting quiz", "error": str(e)}), 500


def _build_assignment_submission_status(assignment, submission):
    """Build submission_status dict, including 'needs_revision' when
    an instructor has requested modifications."""
    if not submission:
        status = 'not_submitted'
        # Check if overdue
        try:
            if assignment.due_date:
                from datetime import datetime as dt
                due = assignment.due_date
                if isinstance(due, str):
                    due = dt.fromisoformat(due.replace('Z', '+00:00'))
                if due < dt.utcnow():
                    status = 'late'
        except Exception:
            pass
        return {
            'submitted': False,
            'status': status,
            'grade': None,
            'feedback': None,
            'submitted_at': None,
            'graded_at': None,
            'grader_name': None,
        }

    revision = assignment_revision_state(submission, assignment)
    base = {
        'submitted': True,
        'id': submission.id,
        'submitted_at': submission.submitted_at.isoformat() if submission.submitted_at else None,
        'grade': submission.grade,
        # The revision reason is a *separate* field. Replacing this with the
        # reason used to hide a failing AI grade and its feedback from the
        # student — exactly when they need it most.
        'feedback': stored_feedback_text(submission.feedback) if submission.feedback else None,
        'modification_requested': bool(revision['modification_requested']),
        'modification_request_reason': (
            revision['modification_request_reason']
            if revision['modification_requested'] else None
        ),
        'can_resubmit': bool(revision['can_resubmit']),
        'graded_at': submission.graded_at.isoformat() if submission.graded_at and submission.grade is not None else None,
        'grader_name': None,
    }

    if submission.grade is not None:
        base['graded_at'] = (
            submission.graded_at.isoformat() if submission.graded_at else None
        )
        try:
            if submission.graded_by:
                grader = User.query.get(submission.graded_by)
                if grader:
                    base['grader_name'] = grader.full_name
        except Exception:
            pass

    # A revision request changes the status, not the recorded grade/feedback.
    if revision['modification_requested']:
        base['status'] = 'needs_revision'
    elif submission.grade is not None:
        base['status'] = 'graded'
        try:
            if submission.graded_by:
                grader = User.query.get(submission.graded_by)
                if grader:
                    base['grader_name'] = grader.full_name
        except Exception:
            pass
    else:
        base['status'] = 'submitted'

    return base


@student_bp.route("/assignments/<int:assignment_id>/details", methods=["GET"])
@student_required
def get_assignment_details(assignment_id):
    """Get detailed assignment information"""
    current_user_id = int(get_jwt_identity())
    
    try:
        assignment = Assignment.query.get_or_404(assignment_id)
        
        # Check enrollment
        enrollment = Enrollment.query.filter_by(
            student_id=current_user_id,
            course_id=assignment.course_id
        ).first()
        
        if not enrollment:
            return jsonify({"message": "Not enrolled in this course"}), 403
        
        # Get submission
        submission = AssignmentSubmission.query.filter_by(
            student_id=current_user_id,
            assignment_id=assignment_id
        ).first()
        
        include_rubric = request.args.get('include_rubric', 'false').lower() == 'true'
        revision = assignment_revision_state(submission, assignment)
        assignment_data = {
            'id': assignment.id,
            'title': assignment.title,
            'description': assignment.description,
            'instructions': assignment.instructions,
            'assignment_type': assignment.assignment_type,
            'max_file_size_mb': assignment.max_file_size_mb,
            'allowed_file_types': assignment.allowed_file_types,
            'due_date': assignment.due_date.isoformat() if assignment.due_date else None,
            'points_possible': assignment.points_possible,
            'is_published': assignment.is_published,
            'created_at': assignment.created_at.isoformat(),
            'updated_at': assignment.updated_at.isoformat(),
            
            # Per-student revision state (the shared assignment flags are only
            # a legacy fallback in assignment_revision_state()).
            'modification_requested': bool(revision['modification_requested']),
            'modification_request_reason': (
                revision['modification_request_reason']
                if revision['modification_requested'] else None
            ),
            'modification_request_at': (
                revision['modification_requested_at'].isoformat()
                if revision['modification_requested_at'] else None
            ),
            'modification_requested_by': (
                assignment.modification_requested_by
                if revision['modification_requested'] else None
            ),
            'can_resubmit': bool(revision['can_resubmit']),
            
            'submission_status': _build_assignment_submission_status(assignment, submission),
        }
        
        if include_rubric:
            _attach_rubric_to_dict(assignment_data)
        
        return jsonify(assignment_data), 200
        
    except Exception as e:
        return jsonify({"message": "Error fetching assignment details", "error": str(e)}), 500

@student_bp.route("/learning-path", methods=["GET"])
@student_required
def get_learning_path():
    """Get personalized learning path recommendations"""
    current_user_id = int(get_jwt_identity())
    
    try:
        # Get student's enrolled courses and progress
        enrollments = Enrollment.query.filter_by(student_id=current_user_id).all()
        
        # Calculate skill levels based on completed courses
        skill_levels = {}
        for enrollment in enrollments:
            course = enrollment.course
            category = course.category or "General"
            
            if category not in skill_levels:
                skill_levels[category] = 0
            
            # Add progress to skill level
            skill_levels[category] += enrollment.progress or 0
        
        # Generate recommended next steps
        recommendations = []
        
        # If no courses taken, recommend beginner courses
        if not enrollments:
            beginner_courses = Course.query.filter_by(
                is_published=True
            ).limit(3).all()
            
            for course in beginner_courses:
                recommendations.append({
                    'type': 'course',
                    'id': course.id,
                    'title': course.title,
                    'description': course.description,
                    'reason': 'Perfect for beginners',
                    'priority': 'high',
                    'estimated_duration': '8 weeks'
                })
        else:
            # Recommend courses based on completed ones
            completed_categories = [e.course.category for e in enrollments if e.progress >= 0.8]
            
            for category in completed_categories:
                advanced_courses = Course.query.filter(
                    Course.category.ilike(f'%{category}%'),
                    Course.is_published == True
                ).limit(2).all()
                
                for course in advanced_courses:
                    if not any(e.course_id == course.id for e in enrollments):
                        recommendations.append({
                            'type': 'course',
                            'id': course.id,
                            'title': course.title,
                            'description': course.description,
                            'reason': f'Continue your {category} journey',
                            'priority': 'medium',
                            'estimated_duration': '8 weeks'
                        })
        
        learning_path = {
            'current_level': 'Intermediate' if len(enrollments) > 2 else 'Beginner',
            'completed_courses': len([e for e in enrollments if e.progress >= 1.0]),
            'skill_levels': skill_levels,
            'recommendations': recommendations[:5],  # Limit to top 5
            'next_milestone': 'Complete 5 courses to unlock advanced track'
        }
        
        return jsonify(learning_path), 200
        
    except Exception as e:
        return jsonify({"message": "Error generating learning path", "error": str(e)}), 500


# --- Student Project Routes ---
@student_bp.route("/projects", methods=["GET"])
@student_required
def get_student_projects():
    """Get all projects for enrolled courses, filtered by cohort-released modules."""
    try:
        current_user_id = int(get_jwt_identity())

        enrollments = Enrollment.query.filter_by(student_id=current_user_id).all()
        if not enrollments:
            return jsonify([]), 200

        released_module_ids = set()
        enrolled_course_ids = set()
        for enrollment in enrollments:
            enrolled_course_ids.add(enrollment.course_id)
            course = Course.query.get(enrollment.course_id)
            if not course:
                continue
            cohort_id = enrollment.application_window_id
            released_modules = course.get_released_modules(cohort_id=cohort_id)
            for mod in released_modules:
                released_module_ids.add(mod.id)

        projects = Project.query.filter(
            Project.course_id.in_(enrolled_course_ids),
            Project.is_published == True
        ).order_by(Project.due_date.asc()).all()

        # Filter projects: keep only those whose module_ids overlap with released modules
        filtered_projects = []
        for project in projects:
            project_module_ids = project.get_modules()  # returns list of ints from JSON
            if not project_module_ids:
                # Course-level project (no specific modules) — always show
                filtered_projects.append(project)
            elif released_module_ids and any(mid in released_module_ids for mid in project_module_ids):
                filtered_projects.append(project)
        
        result = []
        for project in filtered_projects:
            # A teammate may not own the shared submission row. Use the
            # canonical team lookup so everyone sees the same work/grade.
            submission = find_team_submission(
                project, current_user_id, prefer_team_row=False
            )
            
            # Build submission status
            submission_status = {
                'submitted': submission is not None,
                'status': 'not_submitted'
            }
            
            if submission:
                submission_status['id'] = submission.id
                submission_status['submitted_at'] = submission.submitted_at.isoformat() if submission.submitted_at else None
                submission_status['is_late'] = submission.submitted_at > project.due_date if submission.submitted_at and project.due_date else False
                
                state = submission.modification_state()
                if state['modification_requested']:
                    # The revision reason lives in its own field; feedback is
                    # never replaced by it, even when resubmission is closed.
                    submission_status['status'] = 'needs_revision'
                    submission_status['modification_request_reason'] = state['modification_request_reason']
                    submission_status['can_resubmit'] = bool(state['can_resubmit'])
                    if submission.grade is not None:
                        submission_status['grade'] = submission.grade
                    if submission.feedback:
                        submission_status['feedback'] = stored_feedback_text(submission.feedback)
                    if submission.graded_at:
                        submission_status['graded_at'] = submission.graded_at.isoformat()
                    if submission.grader:
                        submission_status['grader_name'] = submission.grader.full_name
                elif submission.grade is not None:
                    submission_status['status'] = 'graded'
                    submission_status['grade'] = submission.grade
                    submission_status['feedback'] = stored_feedback_text(submission.feedback) if submission.feedback else None
                    submission_status['graded_at'] = submission.graded_at.isoformat() if submission.graded_at else None
                    if submission.grader:
                        submission_status['grader_name'] = submission.grader.full_name
                else:
                    submission_status['status'] = 'submitted'
            else:
                # Check if overdue
                if project.due_date < datetime.utcnow():
                    submission_status['status'] = 'late'
                    days_late = (datetime.utcnow() - project.due_date).days
                    submission_status['days_late'] = days_late
                    submission_status['is_late'] = True
                else:
                    submission_status['is_late'] = False
            
            project_data = project.to_dict()
            project_data['course_title'] = project.course.title
            # The project row is shared; expose this student's revision state.
            student_state = submission.modification_state() if submission else None
            project_data['modification_requested'] = bool(
                student_state and student_state['modification_requested']
            )
            project_data['can_resubmit'] = bool(
                student_state and student_state['can_resubmit']
            )
            project_data['modification_request_reason'] = (
                student_state['modification_request_reason'] if student_state else None
            )
            # Resolve module names from module_ids
            project_mod_ids = project.get_modules()
            if project_mod_ids:
                mod_names = [m.title for m in Module.query.filter(Module.id.in_(project_mod_ids)).all()]
                project_data['module_titles'] = mod_names
            else:
                project_data['module_titles'] = []
            project_data['submission_status'] = submission_status
            result.append(project_data)
        
        return jsonify(result), 200
        
    except Exception as e:
        return jsonify({"message": "Error fetching projects", "error": str(e)}), 500


@student_bp.route("/projects/<int:project_id>/details", methods=["GET"])
@student_required
def get_student_project_details(project_id):
    """Get detailed project information with submission status"""
    try:
        current_user_id = int(get_jwt_identity())
        
        project = Project.query.get(project_id)
        if not project:
            return jsonify({"message": "Project not found"}), 404
        
        # Verify student is enrolled in the course
        enrollment = Enrollment.query.filter_by(
            student_id=current_user_id,
            course_id=project.course_id
        ).first()
        
        if not enrollment:
            return jsonify({"message": "You are not enrolled in this course"}), 403
        
        # A collaborative submission is shared; teammates may not own the
        # row that carries the work or the grade.
        submission = find_team_submission(
            project, current_user_id, prefer_team_row=False
        )
        
        include_rubric = request.args.get('include_rubric', 'false').lower() == 'true'
        project_data = project.to_dict(include_modules=True)
        project_data['course_title'] = project.course.title
        
        # Attach rubric data if requested
        if include_rubric:
            _attach_rubric_to_dict(project_data)
        
        # A team row scaffolded by the instructor holds no text, no file and no
        # outcome yet. Counting it as a submission shows the student a "Submitted"
        # badge with no way to start the work, so only rows that actually carry
        # content or a recorded grade/feedback count as handed in.
        has_content = False
        has_outcome = False
        if submission:
            has_content = bool(
                (submission.text_content and submission.text_content.strip())
                or submission.file_path
            )
            has_outcome = submission.grade is not None or bool(submission.feedback)
        is_handed_in = bool(submission) and (has_content or has_outcome)

        # Build submission_status dict
        submission_status = {
            'submitted': is_handed_in,
            'status': 'not_submitted',
            'is_late': False
        }
        
        submission_data = None
        if submission:
            submission_data = submission.to_dict()
            submission_data['is_late'] = submission.submitted_at > project.due_date if submission.submitted_at and project.due_date else False
            if submission.grader:
                submission_data['grader_name'] = submission.grader.full_name
        
        if is_handed_in:
            submission_status['submitted'] = True
            submission_status['id'] = submission.id
            submission_status['submitted_at'] = submission.submitted_at.isoformat() if submission.submitted_at else None
            submission_status['is_late'] = submission_data['is_late']
            
            state = submission.modification_state() if submission else None
            if state and state['modification_requested']:
                submission_status['status'] = 'needs_revision'
                submission_status['modification_request_reason'] = state['modification_request_reason']
                submission_status['can_resubmit'] = bool(state['can_resubmit'])
                if submission.grade is not None:
                    submission_status['grade'] = submission.grade
                if submission.feedback:
                    submission_status['feedback'] = stored_feedback_text(submission.feedback)
                if submission.graded_at:
                    submission_status['graded_at'] = submission.graded_at.isoformat()
                if submission.grader:
                    submission_status['grader_name'] = submission.grader.full_name
            elif submission.grade is not None:
                submission_status['status'] = 'graded'
                submission_status['grade'] = submission.grade
                submission_status['feedback'] = stored_feedback_text(submission.feedback) if submission.feedback else None
                submission_status['graded_at'] = submission.graded_at.isoformat() if submission.graded_at else None
                if submission.grader:
                    submission_status['grader_name'] = submission.grader.full_name
            else:
                submission_status['status'] = 'submitted'
        else:
            if project.due_date and project.due_date < datetime.utcnow():
                submission_status['status'] = 'late'
                submission_status['is_late'] = True
                submission_status['days_late'] = (datetime.utcnow() - project.due_date).days
        
        project_data['submission_status'] = submission_status
        state = submission.modification_state() if submission else None
        project_data['modification_requested'] = bool(state and state['modification_requested'])
        project_data['can_resubmit'] = bool(state and state['can_resubmit'])
        project_data['modification_request_reason'] = state['modification_request_reason'] if state else None
        
        result = {
            'project': project_data,
            'submission': submission_data
        }
        
        return jsonify(result), 200
        
    except Exception as e:
        return jsonify({"message": "Error fetching project details", "error": str(e)}), 500


def _display_name(user):
    """A name that is never "None None" — first/last are often unset."""
    name = f"{user.first_name or ''} {user.last_name or ''}".strip()
    return name or user.username or user.email or f"User {user.id}"


def _find_team_submission(project_id, student_id):
    """Return ``(submission, member_ids)`` for the team the student belongs to.

    A team is one ProjectSubmission row: the primary submitter
    (``student_id``) plus the other member ids stored as JSON in
    ``team_members``. Returns ``(None, set())`` when the student is on no team
    for this project.
    """
    from ..services.project_scoring_service import team_member_ids as collect_team_member_ids

    project = Project.query.get(project_id)
    submission = find_team_submission(project, student_id, prefer_team_row=True)
    if submission is None:
        return None, set()
    return submission, collect_team_member_ids(project, submission)


def _member_phone(user, course_id):
    """Phone number for a team member, falling back to their application form.

    ``users.phone_number`` is optional and usually blank, but every applicant
    leaves a number on the application form, so look at the application this
    enrollment came from — and failing that, any application filed with the
    same email address.
    """
    phone = (user.phone_number or "").strip()
    if phone:
        return phone

    enrollment = Enrollment.query.filter(
        Enrollment.student_id == user.id,
        Enrollment.course_id == course_id,
        Enrollment.application_id.isnot(None),
    ).order_by(Enrollment.id.desc()).first()
    if enrollment and enrollment.application and enrollment.application.phone:
        return enrollment.application.phone.strip()

    application = (
        CourseApplication.query
        .filter(db.func.lower(CourseApplication.email) == (user.email or "").lower())
        .order_by(CourseApplication.id.desc())
        .first()
    )
    if application and application.phone:
        return application.phone.strip()

    return ""


@student_bp.route("/projects/<int:project_id>/my-team", methods=["GET"])
@student_required
def get_student_team_info(project_id):
    """
    Get the current student's team information for a collaborative project.
    Returns team members with contact info, submission status, and project details.
    """
    try:
        current_user_id = int(get_jwt_identity())
        
        project = Project.query.get_or_404(project_id)
        
        # Verify student is enrolled in the course
        enrollment = Enrollment.query.filter_by(
            student_id=current_user_id,
            course_id=project.course_id
        ).first()
        
        if not enrollment:
            return jsonify({"message": "You are not enrolled in this course"}), 403
        
        # Check if collaboration is enabled
        if not project.collaboration_allowed:
            return jsonify({"message": "This project does not have collaboration enabled"}), 400
        
        # Find the submission where the student is a member
        my_submission, team_member_ids = _find_team_submission(
            project_id, current_user_id
        )
        
        if not my_submission:
            return jsonify({
                "message": "You are not assigned to any team for this project",
                "in_team": False,
                "team": None,
                "project": project.to_dict(),
                "submission": None
            }), 200
        
        # Build team members list
        team_members = []
        for mid in team_member_ids:
            user = User.query.get(mid)
            if user:
                team_members.append({
                    "id": user.id,
                    "name": _display_name(user),
                    "email": user.email,
                    "phone": _member_phone(user, project.course_id),
                    "is_primary": user.id == my_submission.student_id,
                    "is_me": user.id == current_user_id
                })
        
        # Build submission status
        submission_status = {
            "id": my_submission.id,
            "submitted": my_submission.file_path is not None or bool(my_submission.text_content),
            "submitted_at": my_submission.submitted_at.isoformat() if my_submission.submitted_at else None,
            "text_content": my_submission.text_content,
            "file_path": my_submission.file_path,
            "file_name": my_submission.file_name,
            "grade": my_submission.grade,
            "feedback": my_submission.feedback,
            "graded_at": my_submission.graded_at.isoformat() if my_submission.graded_at else None,
            "graded_by": my_submission.graded_by,
            "is_late": (my_submission.submitted_at > project.due_date) if my_submission.submitted_at and project.due_date else False
        }
        
        revision = my_submission.modification_state()
        if revision['modification_requested'] and revision['can_resubmit']:
            submission_status["needs_revision"] = True
            submission_status["modification_reason"] = revision['modification_request_reason']
        else:
            submission_status["needs_revision"] = False
        
        return jsonify({
            "message": "Team info retrieved successfully",
            "in_team": True,
            "team": {
                "submission_id": my_submission.id,
                "members": team_members,
                "member_count": len(team_members),
                "created_at": my_submission.submitted_at.isoformat() if my_submission.submitted_at else None
            },
            "project": {
                "id": project.id,
                "title": project.title,
                "description": project.description,
                "course_id": project.course_id,
                "course_title": project.course.title if project.course else "",
                "due_date": project.due_date.isoformat() if project.due_date else None,
                "points_possible": project.points_possible,
                "submission_format": project.submission_format,
                "max_file_size_mb": project.max_file_size_mb,
                "allowed_file_types": project.allowed_file_types,
                "modification_requested": revision['modification_requested'],
                "can_resubmit": revision['can_resubmit'],
                "modification_request_reason": revision['modification_request_reason']
            },
            "submission": submission_status,
            "enrollment": {
                "id": enrollment.id,
                "cohort_label": enrollment.cohort_label or (enrollment.application_window.cohort_label if enrollment.application_window else None),
                "course_title": enrollment.course.title if enrollment.course else ""
            }
        }), 200
        
    except Exception as e:
        logger.error(f"Error fetching student team info: {str(e)}", exc_info=True)
        return jsonify({"message": "Error fetching team info", "error": str(e)}), 500


@student_bp.route("/projects/<int:project_id>/team/chat", methods=["GET"])
@student_required
def get_team_chat(project_id):
    """Messages in this student's team room.

    Polling clients pass ``?after=<last id>`` and only receive what is new;
    the first load (no ``after``) returns the most recent window, oldest first.
    """
    try:
        current_user_id = int(get_jwt_identity())

        project = Project.query.get(project_id)
        if not project:
            return jsonify({"message": "Project not found"}), 404
        if not project.collaboration_allowed:
            return jsonify({
                "message": "This project does not have collaboration enabled"
            }), 400

        submission, _member_ids = _find_team_submission(project_id, current_user_id)
        if not submission:
            return jsonify({
                "message": "You are not assigned to any team for this project",
                "submission_id": None,
                "viewer_id": current_user_id,
                "messages": [],
            }), 403

        try:
            after_id = int(request.args.get("after", 0))
        except (TypeError, ValueError):
            after_id = 0
        try:
            limit = int(request.args.get("limit", 100))
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 200))

        query = TeamChatMessage.query.filter_by(submission_id=submission.id)
        if after_id > 0:
            messages = (
                query.filter(TeamChatMessage.id > after_id)
                .order_by(TeamChatMessage.id.asc())
                .limit(limit)
                .all()
            )
        else:
            messages = list(
                reversed(
                    query.order_by(TeamChatMessage.id.desc()).limit(limit).all()
                )
            )

        return jsonify({
            "submission_id": submission.id,
            "viewer_id": current_user_id,
            "messages": [m.to_dict() for m in messages],
        }), 200

    except Exception as e:
        logger.error(f"Error fetching team chat: {str(e)}", exc_info=True)
        return jsonify({"message": "Error fetching team chat", "error": str(e)}), 500


@student_bp.route("/projects/<int:project_id>/team/chat", methods=["POST"])
@student_required
def send_team_chat_message(project_id):
    """Post one message to this student's team room."""
    try:
        current_user_id = int(get_jwt_identity())

        project = Project.query.get(project_id)
        if not project:
            return jsonify({"message": "Project not found"}), 404
        if not project.collaboration_allowed:
            return jsonify({
                "message": "This project does not have collaboration enabled"
            }), 400

        submission, _member_ids = _find_team_submission(project_id, current_user_id)
        if not submission:
            return jsonify({
                "message": "You are not assigned to any team for this project"
            }), 403

        data = request.get_json(silent=True) or {}
        body = (data.get("body") or "").strip()
        if not body:
            return jsonify({"message": "Message cannot be empty"}), 400
        if len(body) > 2000:
            return jsonify({"message": "Message is too long (2000 characters max)"}), 400

        message = TeamChatMessage(
            submission_id=submission.id,
            sender_id=current_user_id,
            body=body,
        )
        db.session.add(message)
        db.session.commit()

        # Email the rest of the team about the new message. Never let a
        # mail-provider hiccup turn a successfully saved message into a 500.
        try:
            from ..utils.email_notifications import notify_team_of_chat_message

            recipient_ids = _member_ids - {current_user_id}
            recipients = (
                User.query.filter(
                    User.id.in_(list(recipient_ids)),
                    User.email.isnot(None),
                    User.deleted_at.is_(None),
                ).all()
                if recipient_ids
                else []
            )
            if recipients:
                notify_team_of_chat_message(
                    recipients=recipients,
                    sender_name=message.to_dict()["sender_name"],
                    message_body=body,
                    project=project,
                    submission_id=submission.id,
                    sent_at=message.created_at,
                )
        except Exception:
            logger.error(
                "Failed to queue team chat notification emails", exc_info=True
            )

        return jsonify({"message": message.to_dict()}), 201

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error posting team chat message: {str(e)}", exc_info=True)
        return jsonify({"message": "Error posting message", "error": str(e)}), 500


@student_bp.route("/projects/<int:project_id>/submit", methods=["POST"])
@student_required
def submit_project(project_id):
    """Submit a project"""
    try:
        current_user_id = int(get_jwt_identity())
        data = request.get_json() or {}

        project = Project.query.get(project_id)
        if not project:
            return jsonify({"message": "Project not found"}), 404
        
        # Verify student has an ACTIVE enrollment. A terminated or suspended
        # student still has an Enrollment row, so presence alone is not enough.
        enrollment = Enrollment.query.filter_by(
            student_id=current_user_id,
            course_id=project.course_id
        ).first()
        
        if not enrollment:
            return jsonify({"message": "You are not enrolled in this course"}), 403
        if enrollment.status != 'active':
            return jsonify({
                "message": "Your enrollment is not active, so you cannot submit this project."
            }), 403
        
        # Validate team_members against the project's cap before anything else.
        # team_members holds the OTHER members, so the total is one more.
        requested_members = data.get('team_members') or []
        if not isinstance(requested_members, list):
            return jsonify({"message": "team_members must be a list of student ids"}), 400
        try:
            requested_members = {int(m) for m in requested_members}
        except (TypeError, ValueError):
            return jsonify({"message": "team_members must contain only student ids"}), 400

        # A teammate must write into the existing team row, never create a
        # second submission for the same collaborative work.
        existing_submission = find_team_submission(
            project, current_user_id, prefer_team_row=True
        )
        if project.collaboration_allowed:
            roster_owner = (
                int(existing_submission.student_id)
                if existing_submission else current_user_id
            )
            team_members = set(requested_members)
            if existing_submission:
                team_members.update(existing_submission.get_team_members() or [])
            team_members.discard(roster_owner)
            max_team_size = project.max_team_size or 3
            if len(team_members) + 1 > max_team_size:
                return jsonify({
                    "message": f"Team size exceeds the maximum of {max_team_size} members"
                }), 400
            team_members = sorted(team_members)
        else:
            team_members = sorted(requested_members - {current_user_id})
        
        if existing_submission:
            from ..services.project_scoring_service import (
                prepare_project_resubmission, resubmission_check,
            )
            allowed, reason = resubmission_check(project, existing_submission)
            if not allowed:
                return jsonify({"message": reason}), 400

            is_resubmission = existing_submission.submitted_at is not None
            if is_resubmission:
                member_ids = prepare_project_resubmission(
                    project, existing_submission, data
                )
            else:
                # Include the row owner: a teammate submitting into someone
                # else's row still needs that student notified.
                member_ids = set(team_members or [])
                member_ids.add(int(existing_submission.student_id))

            existing_submission.text_content = data.get('text_content')
            # Same Vercel Blob metadata array as assignment submissions; the
            # helper still accepts a legacy bare `file_url` from older clients.
            existing_submission.file_path = serialize_submission_files(data)
            if not is_resubmission:
                existing_submission.submitted_at = now_local()
            if project.collaboration_allowed and team_members:
                existing_submission.set_team_members(team_members)

            from ..talent_passport.hooks import notify_talent_passport
            marker = existing_submission.submitted_at.isoformat()
            event = "project.resubmitted" if is_resubmission else "project.submitted"
            notify_talent_passport(
                event, current_user_id,
                "project_submission", existing_submission.id,
                course_id=project.course_id,
                suffix=marker,
            )
            for member_id in set(member_ids or []):
                if int(member_id) == current_user_id:
                    continue
                notify_talent_passport(
                    event, int(member_id),
                    "project_submission", existing_submission.id,
                    course_id=project.course_id,
                    suffix=f"team:{marker}",
                )

            db.session.commit()

            # In-app notification is the reliable channel; SMTP is optional.
            try:
                from ..services.notification_service import notify_resubmission_received
                owner = User.query.get(project.course.instructor_id) if project.course else None
                student = User.query.get(current_user_id)
                if owner and student:
                    notify_resubmission_received(
                        owner.id, student, project,
                        course_id=project.course_id, is_project=True,
                    )
            except Exception as notif_err:
                logger.warning(
                    f"In-app project resubmission notification failed (non-blocking): {notif_err}"
                )

            aage_job = enqueue_for_submission(
                submission_type='project',
                submission_id=existing_submission.id,
                student_id=current_user_id,
                force=is_resubmission,
            )

            try:
                from ..utils.email_notifications import notify_instructor_of_submission
                notify_instructor_of_submission(
                    existing_submission,
                    is_project=True,
                    has_text=bool(data.get('text_content')),
                    team_size=len(team_members) if project.collaboration_allowed else 0,
                    is_resubmission=is_resubmission,
                )
            except Exception as notif_err:
                logger.warning(
                    f"Instructor project submission notification failed (non-blocking): {notif_err}"
                )

            payload = existing_submission.to_dict()
            payload['aage_job_id'] = aage_job.id if aage_job else None
            return jsonify({
                "message": "Project resubmitted successfully" if is_resubmission
                           else "Project submitted successfully",
                "submission": payload
            }), 200
        
        # Create submission. submitted_at is set explicitly (not left to the
        # model default) so a scaffolded team row is never mistaken for work.
        submission = ProjectSubmission(
            project_id=project_id,
            student_id=current_user_id,
            text_content=data.get('text_content'),
            # The frontend uploads to Vercel Blob and posts file metadata,
            # exactly as it does for assignment submissions.
            file_path=serialize_submission_files(data),
            submitted_at=now_local()
        )
        
        # Handle team members if collaboration allowed (already validated above)
        if project.collaboration_allowed and team_members:
            submission.set_team_members(team_members)
        
        db.session.add(submission)
        db.session.flush()

        from ..talent_passport.hooks import notify_talent_passport
        project_marker = (submission.submitted_at.isoformat()
                          if submission.submitted_at else str(submission.id))
        notify_talent_passport(
            "project.submitted", current_user_id,
            "project_submission", submission.id,
            course_id=project.course_id,
            suffix=project_marker,
        )
        for member_id in set(team_members or []):
            notify_talent_passport(
                "project.submitted", int(member_id),
                "project_submission", submission.id,
                course_id=project.course_id,
                suffix=f"team:{project_marker}",
            )

        db.session.commit()

        try:
            from ..services.notification_service import notify_system
            course = Course.query.get(project.course_id)
            owner = User.query.get(course.instructor_id) if course else None
            if owner:
                notify_system(
                    owner.id,
                    f"Project submitted: {project.title}",
                    "A student submitted a project. Tap to review it.",
                    action_url="/instructor/grading",
                )
        except Exception as notif_err:
            logger.warning(
                f"In-app project submission notification failed (non-blocking): {notif_err}"
            )

        # Mirror the file-upload route: AAGE owns every project grade and
        # selects the spreadsheet specialist when a workbook was submitted.
        aage_job = enqueue_for_submission(
            submission_type='project',
            submission_id=submission.id,
            student_id=current_user_id,
        )

        # Email the instructor that a new project submission arrived (non-blocking)
        try:
            from ..utils.email_notifications import notify_instructor_of_submission
            notify_instructor_of_submission(
                submission,
                is_project=True,
                has_text=bool(data.get('text_content')),
                team_size=len(team_members) if project.collaboration_allowed else 0,
            )
        except Exception as notif_err:
            logger.warning(f"Instructor project submission notification failed (non-blocking): {notif_err}")

        payload = submission.to_dict()
        payload['aage_job_id'] = aage_job.id if aage_job else None
        return jsonify({
            "message": "Project submitted successfully",
            "submission": payload
        }), 201
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Error submitting project", "error": str(e)}), 500
