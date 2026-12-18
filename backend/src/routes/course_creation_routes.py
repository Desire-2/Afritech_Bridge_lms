# Enhanced Course Creation API Routes for Instructors

import logging
from datetime import datetime
from flask import Blueprint, request, jsonify
from flask_jwt_extended import jwt_required, get_jwt_identity
from sqlalchemy.exc import IntegrityError
import json
import os
from werkzeug.utils import secure_filename

from ..models.user_models import db, User, Role
from ..models.course_models import (
    Course, Module, Lesson, Quiz, Question, Answer, 
    Assignment, AssignmentSubmission, Project, ProjectSubmission,
    Enrollment, Submission, Announcement
)
from ..models.student_models import LessonCompletion, UserProgress, StudentNote, StudentBookmark
from ..models.quiz_progress_models import QuizAttempt, UserAnswer
from ..config.course_skill_profiles import get_skill_profile_for_course
from ..utils.media_upload import (
    parse_request_body,
    store_uploaded_file,
    delete_keys_safely,
)
from ..utils.media_validation import MediaValidationError
from ..services.storage import StorageError

logger = logging.getLogger(__name__)

# Helper for role checking
from functools import wraps

def get_user_id():
    """Helper function to get user ID as integer from JWT"""
    try:
        user_id = get_jwt_identity()
        return int(user_id) if user_id is not None else None
    except (ValueError, TypeError) as e:
        logger.error(f"in get_user_id: {e}")
        return None


def parse_iso_datetime(value, field_name):
    """Parse ISO datetime strings, allowing Z suffix, returning None on blanks."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except Exception as exc:  # pylint: disable=broad-except
        raise ValueError(f"Invalid datetime for {field_name}: {value}") from exc

def instructor_required(f):
    @wraps(f)
    @jwt_required()
    def decorated_function(*args, **kwargs):
        current_user_id = get_jwt_identity()
        user = User.query.get(current_user_id)
        
        # Debug logging
        logger.debug(f"- User ID: {current_user_id}")
        logger.debug(f"- User: {user}")
        if user:
            logger.debug(f"- User role: {user.role}")
            if user.role:
                logger.debug(f"- Role name: {user.role.name}")
        
        if not user or not user.role or user.role.name not in ['instructor', 'admin']:
            logger.debug(f"- Access denied for user {current_user_id}")
            return jsonify({"message": "Instructor access required"}), 403
        return f(*args, **kwargs)
    return decorated_function

def course_ownership_required(f):
    @wraps(f)
    @instructor_required
    def decorated_function(*args, **kwargs):
        current_user_id = get_user_id()
        course_id = kwargs.get('course_id') or request.json.get('course_id')
        
        # Debug logging
        logger.debug(f"OWNERSHIP - User ID: {current_user_id} (type: {type(current_user_id)})")
        logger.debug(f"OWNERSHIP - Course ID: {course_id}")
        logger.debug(f"OWNERSHIP - kwargs: {kwargs}")
        
        if course_id:
            course = Course.query.get(course_id)
            logger.debug(f"OWNERSHIP - Course found: {course}")
            if course:
                logger.debug(f"OWNERSHIP - Course instructor_id: {course.instructor_id} (type: {type(course.instructor_id)})")
                logger.debug(f"OWNERSHIP - Match: {course.instructor_id == current_user_id}")
            
            # Check ownership — admin users can access any course
            user = User.query.get(current_user_id)
            is_admin = user and user.role and user.role.name == 'admin'
            
            if not course:
                logger.debug(f"OWNERSHIP - Course not found!")
                return jsonify({"message": "Course not found"}), 404
            
            if not is_admin and course.instructor_id != current_user_id:
                logger.debug(f"OWNERSHIP - Access denied! Not course owner and not admin.")
                return jsonify({"message": "Access denied to this course"}), 403
            
            if is_admin:
                logger.debug(f"OWNERSHIP - Admin access granted to course {course_id}")
        
        return f(*args, **kwargs)
    return decorated_function

course_creation_bp = Blueprint("course_creation_bp", __name__, url_prefix="/api/v1/instructor/courses")

# =====================
# COURSE MANAGEMENT
# =====================

@course_creation_bp.route("", methods=["POST"])
@instructor_required
def create_course():
    """Create a new course. Accepts JSON (existing flow) or multipart with an
    optional `cover_image` file that is stored in R2 (additive)."""
    try:
        data, is_multipart = parse_request_body()
        current_user_id = get_user_id()
        uploaded_keys = []  # compensating deletes if the DB write fails
        
        # Validate required fields
        required_fields = ['title', 'description']
        for field in required_fields:
            if not data.get(field):
                return jsonify({"message": f"{field} is required"}), 400
        
        # Check for duplicate course title
        existing_course = Course.query.filter_by(title=data['title']).first()
        if existing_course:
            return jsonify({"message": "Course with this title already exists"}), 400
        
        try:
            application_start_date = parse_iso_datetime(data.get('application_start_date'), 'application_start_date')
            application_end_date = parse_iso_datetime(data.get('application_end_date'), 'application_end_date')
            cohort_start_date = parse_iso_datetime(data.get('cohort_start_date'), 'cohort_start_date')
            cohort_end_date = parse_iso_datetime(data.get('cohort_end_date'), 'cohort_end_date')
        except ValueError as exc:
            return jsonify({"message": str(exc)}), 400

        if application_start_date and application_end_date and application_end_date < application_start_date:
            return jsonify({"message": "application_end_date must be after application_start_date"}), 400
        if cohort_start_date and cohort_end_date and cohort_end_date < cohort_start_date:
            return jsonify({"message": "cohort_end_date must be after cohort_start_date"}), 400

        course = Course(
            title=data['title'],
            description=data['description'],
            learning_objectives=data.get('learning_objectives', ''),
            target_audience=data.get('target_audience', ''),
            estimated_duration=data.get('estimated_duration', ''),
            instructor_id=current_user_id,  # Already converted to int by helper
            is_published=data.get('is_published', False),
            thumbnail_url=data.get('thumbnail_url'),
            difficulty_level=data.get('difficulty_level'),
            application_start_date=application_start_date,
            application_end_date=application_end_date,
            cohort_start_date=cohort_start_date,
            cohort_end_date=cohort_end_date,
            cohort_label=data.get('cohort_label'),
            application_timezone=data.get('application_timezone') or 'UTC'
        )
        
        db.session.add(course)
        # Flush first: the R2 key scheme needs the course id. The cover upload
        # happens inside the same transaction so a failure rolls back cleanly
        # (no orphan course, no orphan object).
        db.session.flush()

        if is_multipart:
            cover_file = request.files.get('cover_image')
            if cover_file and cover_file.filename:
                try:
                    cover_key, _meta = store_uploaded_file(
                        'cover', cover_file, course_id=course.id
                    )
                    uploaded_keys.append(cover_key)
                    course.cover_image_key = cover_key
                except MediaValidationError as exc:
                    db.session.rollback()
                    return jsonify({"message": str(exc)}), exc.status
                except StorageError as exc:
                    db.session.rollback()
                    delete_keys_safely(uploaded_keys)
                    return jsonify({"message": exc.message}), exc.status_code

        try:
            db.session.commit()
        except Exception:
            # DB write failed after an R2 upload -> delete what we uploaded
            db.session.rollback()
            delete_keys_safely(uploaded_keys)
            raise
        
        try:
            course_dict = course.to_dict()
        except Exception as e:
            logger.error(f"in course.to_dict() after creation: {str(e)}")
            import traceback
            traceback.print_exc()
            # Return basic course info without to_dict
            return jsonify({
                "message": "Course created successfully",
                "course": {
                    "id": course.id,
                    "title": course.title,
                    "description": course.description
                }
            }), 201
        
        return jsonify({
            "message": "Course created successfully",
            "course": course_dict
        }), 201
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Failed to create course", "error": str(e)}), 500

@course_creation_bp.route("/<int:course_id>", methods=["PUT"])
@course_ownership_required
def update_course(course_id):
    """Update an existing course"""
    try:
        course = Course.query.get_or_404(course_id)
        data, is_multipart = parse_request_body()

        # --- Cover image replace (additive) ---
        # New object is uploaded FIRST, the key is written, the transaction
        # commits, and only then is the old object deleted.
        uploaded_keys = []
        old_cover_key = course.cover_image_key
        new_cover_key = None
        if is_multipart:
            cover_file = request.files.get('cover_image')
            if cover_file and cover_file.filename:
                try:
                    new_cover_key, _meta = store_uploaded_file(
                        'cover', cover_file, course_id=course.id
                    )
                    uploaded_keys.append(new_cover_key)
                    course.cover_image_key = new_cover_key
                except MediaValidationError as exc:
                    db.session.rollback()
                    return jsonify({"message": str(exc)}), exc.status
                except StorageError as exc:
                    db.session.rollback()
                    delete_keys_safely(uploaded_keys)
                    return jsonify({"message": exc.message}), exc.status_code
        if not new_cover_key and 'cover_image_key' in data:
            # Key produced by the presign+confirm flow — must live in this
            # course's cover namespace.
            candidate = data.get('cover_image_key')
            if candidate and not str(candidate).startswith(f'courses/{course.id}/cover/'):
                return jsonify({"message": "cover_image_key does not belong to this course"}), 400
            new_cover_key = candidate or None
            if new_cover_key and new_cover_key != old_cover_key:
                uploaded_keys.append(new_cover_key)  # unchanged key is never cleaned up
            course.cover_image_key = new_cover_key

        # Update course fields
        if 'title' in data:
            course.title = data['title']
        if 'description' in data:
            course.description = data['description']
        if 'learning_objectives' in data:
            course.learning_objectives = data['learning_objectives']
        if 'target_audience' in data:
            course.target_audience = data['target_audience']
        if 'estimated_duration' in data:
            course.estimated_duration = data['estimated_duration']
        if 'is_published' in data:
            course.is_published = data['is_published']
        if 'thumbnail_url' in data:
            course.thumbnail_url = data['thumbnail_url']
        if 'difficulty_level' in data:
            course.difficulty_level = data['difficulty_level']

        try:
            if 'application_start_date' in data:
                course.application_start_date = parse_iso_datetime(data.get('application_start_date'), 'application_start_date')
            if 'application_end_date' in data:
                course.application_end_date = parse_iso_datetime(data.get('application_end_date'), 'application_end_date')
            if 'cohort_start_date' in data:
                course.cohort_start_date = parse_iso_datetime(data.get('cohort_start_date'), 'cohort_start_date')
            if 'cohort_end_date' in data:
                course.cohort_end_date = parse_iso_datetime(data.get('cohort_end_date'), 'cohort_end_date')
        except ValueError as exc:
            return jsonify({"message": str(exc)}), 400

        if 'cohort_label' in data:
            course.cohort_label = data.get('cohort_label') or None
        if 'application_timezone' in data and data.get('application_timezone'):
            course.application_timezone = data.get('application_timezone')

        if course.application_start_date and course.application_end_date and course.application_end_date < course.application_start_date:
            return jsonify({"message": "application_end_date must be after application_start_date"}), 400
        if course.cohort_start_date and course.cohort_end_date and course.cohort_end_date < course.cohort_start_date:
            return jsonify({"message": "cohort_end_date must be after cohort_start_date"}), 400
        
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            delete_keys_safely(uploaded_keys)  # DB write failed -> compensate
            raise

        # Old object is deleted ONLY AFTER the DB transaction committed.
        if new_cover_key and old_cover_key and old_cover_key != new_cover_key:
            delete_keys_safely([old_cover_key])
        if not new_cover_key and 'cover_image_key' in data and old_cover_key and not course.cover_image_key:
            delete_keys_safely([old_cover_key])  # cover explicitly cleared
        
        return jsonify({
            "message": "Course updated successfully",
            "course": course.to_dict()
        }), 200
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Failed to update course", "error": str(e)}), 500

@course_creation_bp.route("/<int:course_id>", methods=["GET"])
@course_ownership_required
def get_course_details(course_id):
    """Get detailed course information with modules and lessons"""
    try:
        logger.debug(f"ENDPOINT - Getting course details for course_id: {course_id}")
        course = Course.query.get_or_404(course_id)
        logger.debug(f"ENDPOINT - Course found: {course}")
        
        logger.debug(f"ENDPOINT - Converting course to dict...")
        try:
            course_data = course.to_dict(include_modules=True)
            logger.debug(f"ENDPOINT - Course data converted successfully")
        except Exception as e:
            logger.error(f"in course.to_dict(): {str(e)}")
            import traceback
            traceback.print_exc()
            return jsonify({"message": "Error converting course data", "error": str(e)}), 500
        
        # Include assignments, quizzes, and projects
        logger.debug(f"ENDPOINT - Getting assignments...")
        try:
            assignments = Assignment.query.filter_by(course_id=course_id).all()
            logger.debug(f"ENDPOINT - Getting quizzes...")
            quizzes = Quiz.query.filter_by(course_id=course_id).all()
            logger.debug(f"ENDPOINT - Getting projects...")
            projects = Project.query.filter_by(course_id=course_id).all()
        except Exception as e:
            logger.error(f"getting assessments: {str(e)}")
            import traceback
            traceback.print_exc()
            return jsonify({"message": "Error getting assessments", "error": str(e)}), 500
        
        logger.debug(f"ENDPOINT - Building final response...")
        try:
            course_data['skill_assessment_config'] = get_skill_profile_for_course(
                course_title=course.title,
                course_category=getattr(course, 'category', None)
            )
            course_data.update({
                'assignments': [assignment.to_dict() for assignment in assignments],
                'quizzes': [quiz.to_dict() for quiz in quizzes],
                'projects': [project.to_dict(include_modules=True) for project in projects]
            })
        except Exception as e:
            logger.error(f"building response: {str(e)}")
            import traceback
            traceback.print_exc()
            return jsonify({"message": "Error building response", "error": str(e)}), 500
        
        logger.debug(f"ENDPOINT - Returning response...")
        return jsonify(course_data), 200
        
    except Exception as e:
        return jsonify({"message": "Failed to fetch course details", "error": str(e)}), 500

# =====================
# MODULE MANAGEMENT
# =====================

@course_creation_bp.route("/<int:course_id>/modules", methods=["POST"])
@course_ownership_required
def create_module(course_id):
    """Create a new module in a course"""
    try:
        data = request.get_json()
        
        # Validate required fields
        if not data.get('title'):
            return jsonify({"message": "Module title is required"}), 400
        
        # Get the next order number
        last_module = Module.query.filter_by(course_id=course_id).order_by(Module.order.desc()).first()
        next_order = (last_module.order + 1) if last_module else 1
        
        module = Module(
            title=data['title'],
            description=data.get('description', ''),
            learning_objectives=data.get('learning_objectives', ''),
            course_id=course_id,
            order=data.get('order', next_order),
            is_published=data.get('is_published', False)
        )
        
        db.session.add(module)
        db.session.commit()
        
        return jsonify({
            "message": "Module created successfully",
            "module": module.to_dict()
        }), 201
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Failed to create module", "error": str(e)}), 500

@course_creation_bp.route("/<int:course_id>/modules/<int:module_id>", methods=["PUT"])
@course_ownership_required
def update_module(course_id, module_id):
    """Update a module"""
    try:
        module = Module.query.filter_by(id=module_id, course_id=course_id).first_or_404()
        data = request.get_json()
        
        # Update module fields
        if 'title' in data:
            module.title = data['title']
        if 'description' in data:
            module.description = data['description']
        if 'learning_objectives' in data:
            module.learning_objectives = data['learning_objectives']
        if 'order' in data:
            module.order = data['order']
        if 'is_published' in data:
            module.is_published = data['is_published']
        
        db.session.commit()
        
        return jsonify({
            "message": "Module updated successfully",
            "module": module.to_dict()
        }), 200
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Failed to update module", "error": str(e)}), 500

@course_creation_bp.route("/<int:course_id>/modules/reorder", methods=["PUT"])
@course_ownership_required
def reorder_modules(course_id):
    """Reorder modules in a course"""
    try:
        data = request.get_json()
        module_orders = data.get('module_orders', [])  # List of {"id": module_id, "order": new_order}
        
        for item in module_orders:
            module = Module.query.filter_by(id=item['id'], course_id=course_id).first()
            if module:
                module.order = item['order']
        
        db.session.commit()
        
        return jsonify({"message": "Modules reordered successfully"}), 200
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Failed to reorder modules", "error": str(e)}), 500

@course_creation_bp.route("/<int:course_id>/modules/<int:module_id>", methods=["DELETE"])
@course_ownership_required
def delete_module(course_id, module_id):
    """Delete a module and all its dependent records"""
    try:
        module = Module.query.filter_by(id=module_id, course_id=course_id).first_or_404()

        # Import models that reference modules/lessons without cascade delete
        from ..models.student_models import (
            ModuleProgress, AssessmentAttempt, StudentSkillBadge,
            StudentSuspension
        )
        from ..models.quiz_progress_models import ModuleCompletion

        # Collect lesson IDs and quiz IDs belonging to this module
        lesson_ids = [l.id for l in Lesson.query.filter_by(module_id=module_id).all()]
        quiz_ids = [q.id for q in Quiz.query.filter_by(module_id=module_id).all()]

        # --- Clean up records referencing lessons in this module ---
        if lesson_ids:
            # Submissions linked to lessons
            Submission.query.filter(
                Submission.lesson_id.in_(lesson_ids)
            ).delete(synchronize_session=False)
            # Lesson completions
            LessonCompletion.query.filter(
                LessonCompletion.lesson_id.in_(lesson_ids)
            ).delete(synchronize_session=False)
            # Student notes
            StudentNote.query.filter(
                StudentNote.lesson_id.in_(lesson_ids)
            ).delete(synchronize_session=False)
            # Nullify current_lesson_id in UserProgress
            UserProgress.query.filter(
                UserProgress.current_lesson_id.in_(lesson_ids)
            ).update({UserProgress.current_lesson_id: None}, synchronize_session=False)

        # --- Clean up records referencing quizzes in this module ---
        if quiz_ids:
            # Quiz attempt answers then attempts (cascade should handle, but be safe)
            attempt_ids = [a.id for a in QuizAttempt.query.filter(
                QuizAttempt.quiz_id.in_(quiz_ids)
            ).all()]
            if attempt_ids:
                UserAnswer.query.filter(
                    UserAnswer.quiz_attempt_id.in_(attempt_ids)
                ).delete(synchronize_session=False)
                QuizAttempt.query.filter(
                    QuizAttempt.id.in_(attempt_ids)
                ).delete(synchronize_session=False)
            # Submissions linked to quizzes
            Submission.query.filter(
                Submission.quiz_id.in_(quiz_ids)
            ).delete(synchronize_session=False)

        # --- Clean up records referencing this module directly ---
        ModuleProgress.query.filter_by(module_id=module_id).delete(synchronize_session=False)
        ModuleCompletion.query.filter_by(module_id=module_id).delete(synchronize_session=False)
        AssessmentAttempt.query.filter_by(module_id=module_id).delete(synchronize_session=False)
        StudentSkillBadge.query.filter_by(module_id=module_id).delete(synchronize_session=False)
        StudentSuspension.query.filter_by(failed_module_id=module_id).delete(synchronize_session=False)

        # Now delete the module (cascades to lessons, quizzes, assignments, etc.)
        db.session.delete(module)
        db.session.commit()

        return jsonify({"message": "Module deleted successfully"}), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"Failed to delete module {module_id}: {str(e)}")
        return jsonify({"message": "Failed to delete module", "error": str(e)}), 500

# =====================
# LESSON MANAGEMENT
# =====================

@course_creation_bp.route("/<int:course_id>/modules/<int:module_id>/lessons", methods=["POST"])
@course_ownership_required
def create_lesson(course_id, module_id):
    """Create a new lesson in a module"""
    try:
        logger.debug(f"LESSON - Creating lesson for course_id: {course_id}, module_id: {module_id}")
        
        # Verify module belongs to course
        module = Module.query.filter_by(id=module_id, course_id=course_id).first()
        if not module:
            logger.error(f"LESSON - Module not found: module_id={module_id}, course_id={course_id}")
            return jsonify({
                "message": f"Module with ID {module_id} not found in course {course_id}. Please create a module first before adding lessons.",
                "error": "MODULE_NOT_FOUND"
            }), 404
        logger.debug(f"LESSON - Module found: {module}")
        
        data, is_multipart = parse_request_body()
        logger.debug(f"LESSON - Request data: {data}")
        uploaded_keys = []  # compensating deletes if the DB write fails
        # A video arrives either as a multipart file, or (large-file flow)
        # as `media_pending: true` in JSON — uploaded right after the create
        # via the key-only update. Both mean content_data may be empty.
        has_video_file = (is_multipart and bool(request.files.get('video'))) or bool(
            data.get('media_pending')
        )
        
        # Validate required fields (content_data may be empty when a video
        # file is attached — the player resolves it via video_key instead)
        required_fields = ['title', 'content_type']
        if not has_video_file:
            required_fields.append('content_data')
        for field in required_fields:
            if not data.get(field):
                logger.debug(f"LESSON - Missing field: {field}")
                return jsonify({"message": f"{field} is required"}), 400
        if has_video_file and not data.get('content_data'):
            data['content_data'] = ''
        
        # Get the next order number
        last_lesson = Lesson.query.filter_by(module_id=module_id).order_by(Lesson.order.desc()).first()
        next_order = (last_lesson.order + 1) if last_lesson else 1
        logger.debug(f"LESSON - Next order: {next_order}")
        
        logger.debug(f"LESSON - Creating lesson object...")
        lesson = Lesson(
            title=data['title'],
            content_type=data['content_type'],
            content_data=data['content_data'],
            description=data.get('description', ''),
            learning_objectives=data.get('learning_objectives', ''),
            module_id=module_id,
            order=data.get('order', next_order),
            duration_minutes=data.get('duration_minutes'),
            is_published=data.get('is_published', False)
        )
        
        logger.debug(f"LESSON - Adding to session...")
        db.session.add(lesson)
        # Flush so lesson.id exists for the R2 key scheme; media is uploaded
        # inside the same transaction (rollback = no orphan course row and no
        # orphan object).
        db.session.flush()

        if is_multipart:
            try:
                for field, kind in (
                    ('video', 'lesson_video'),
                    ('thumbnail', 'lesson_thumbnail'),
                ):
                    f = request.files.get(field)
                    if f and f.filename:
                        key, _meta = store_uploaded_file(
                            'video' if kind == 'lesson_video' else 'thumbnail',
                            f, course_id=course_id, lesson_id=lesson.id,
                        )
                        uploaded_keys.append(key)
                        if kind == 'lesson_video':
                            lesson.video_key = key
                        else:
                            lesson.thumbnail_key = key
                resources_files = request.files.getlist('resources')
                resource_entries = []
                for f in resources_files:
                    if f and f.filename:
                        key, meta = store_uploaded_file(
                            'resource', f, course_id=course_id, lesson_id=lesson.id,
                        )
                        uploaded_keys.append(key)
                        resource_entries.append({'key': key, **meta})
                if resource_entries:
                    lesson.resources = json.dumps(resource_entries)
            except MediaValidationError as exc:
                db.session.rollback()
                delete_keys_safely(uploaded_keys)
                return jsonify({"message": str(exc)}), exc.status
            except StorageError as exc:
                db.session.rollback()
                delete_keys_safely(uploaded_keys)
                return jsonify({"message": exc.message}), exc.status_code

        logger.debug(f"LESSON - Committing...")
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            delete_keys_safely(uploaded_keys)  # DB write failed -> compensate
            raise
        logger.debug(f"LESSON - Success!")
        
        return jsonify({
            "message": "Lesson created successfully",
            "lesson": lesson.to_dict()
        }), 201
        
    except Exception as e:
        logger.error(f"LESSON - Exception occurred: {e}")
        logger.error(f"LESSON - Exception type: {type(e)}")
        import traceback
        logger.error(f"LESSON - Traceback: {traceback.format_exc()}")
        db.session.rollback()
        return jsonify({"message": "Failed to create lesson", "error": str(e)}), 500

@course_creation_bp.route("/<int:course_id>/modules/<int:module_id>/lessons/<int:lesson_id>", methods=["PUT"])
@course_ownership_required
def update_lesson(course_id, module_id, lesson_id):
    """Update a lesson"""
    try:
        # Verify lesson belongs to module and course
        lesson = Lesson.query.join(Module).filter(
            Lesson.id == lesson_id,
            Lesson.module_id == module_id,
            Module.course_id == course_id
        ).first_or_404()
        
        data, is_multipart = parse_request_body()

        # --- Media replace (additive) ---
        # Upload the new object first, commit the key, then delete the old
        # object AFTER the transaction commits. Never delete first.
        uploaded_keys = []
        old_media_keys = {
            'video': lesson.video_key,
            'thumbnail': lesson.thumbnail_key,
            'resources': [r.get('key') for r in lesson.get_resources() if r.get('key')],
        }

        if is_multipart:
            try:
                f = request.files.get('video')
                if f and f.filename:
                    key, _meta = store_uploaded_file(
                        'video', f, course_id=course_id, lesson_id=lesson.id,
                    )
                    uploaded_keys.append(key)
                    lesson.video_key = key
                f = request.files.get('thumbnail')
                if f and f.filename:
                    key, _meta = store_uploaded_file(
                        'thumbnail', f, course_id=course_id, lesson_id=lesson.id,
                    )
                    uploaded_keys.append(key)
                    lesson.thumbnail_key = key
                resources_files = request.files.getlist('resources')
                if resources_files:
                    resource_entries = []
                    for f in resources_files:
                        if f and f.filename:
                            key, meta = store_uploaded_file(
                                'resource', f, course_id=course_id, lesson_id=lesson.id,
                            )
                            uploaded_keys.append(key)
                            resource_entries.append({'key': key, **meta})
                    if resource_entries:
                        lesson.resources = json.dumps(resource_entries)
            except MediaValidationError as exc:
                db.session.rollback()
                delete_keys_safely(uploaded_keys)
                return jsonify({"message": str(exc)}), exc.status
            except StorageError as exc:
                db.session.rollback()
                delete_keys_safely(uploaded_keys)
                return jsonify({"message": exc.message}), exc.status_code

        # JSON keys produced by the presign+confirm flow (namespace-checked)
        if 'video_key' in data and not is_multipart:
            candidate = data.get('video_key')
            if candidate and not str(candidate).startswith(f'courses/{course_id}/lessons/{lesson_id}/video/'):
                return jsonify({"message": "video_key does not belong to this lesson"}), 400
            if candidate and candidate != old_media_keys['video']:
                uploaded_keys.append(candidate)  # unchanged keys are never cleaned up
            lesson.video_key = candidate or None
        if 'thumbnail_key' in data and not is_multipart:
            candidate = data.get('thumbnail_key')
            if candidate and not str(candidate).startswith(f'courses/{course_id}/lessons/{lesson_id}/thumbnail/'):
                return jsonify({"message": "thumbnail_key does not belong to this lesson"}), 400
            if candidate and candidate != old_media_keys['thumbnail']:
                uploaded_keys.append(candidate)
            lesson.thumbnail_key = candidate or None
        if 'resources' in data and not is_multipart and isinstance(data.get('resources'), list):
            entries = []
            old_resource_keys = set(old_media_keys['resources'])
            for item in data['resources']:
                if not isinstance(item, dict) or not item.get('key'):
                    continue
                if not str(item['key']).startswith(f'courses/{course_id}/lessons/{lesson_id}/resources/'):
                    return jsonify({"message": "resource key does not belong to this lesson"}), 400
                entries.append(item)
                if item['key'] not in old_resource_keys:
                    uploaded_keys.append(item['key'])
            lesson.resources = json.dumps(entries)
        if 'video_duration_seconds' in data:
            try:
                lesson.video_duration_seconds = float(data['video_duration_seconds']) if data['video_duration_seconds'] not in (None, '') else None
            except (TypeError, ValueError):
                return jsonify({"message": "video_duration_seconds must be a number"}), 400

        # Update lesson fields
        if 'title' in data:
            lesson.title = data['title']
        if 'content_type' in data:
            lesson.content_type = data['content_type']
        if 'content_data' in data:
            lesson.content_data = data['content_data']
        if 'description' in data:
            lesson.description = data['description']
        if 'learning_objectives' in data:
            lesson.learning_objectives = data['learning_objectives']
        if 'order' in data:
            lesson.order = data['order']
        if 'duration_minutes' in data:
            lesson.duration_minutes = data['duration_minutes']
        if 'is_published' in data:
            lesson.is_published = data['is_published']
        
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            delete_keys_safely(uploaded_keys)  # DB write failed -> compensate
            raise

        # Delete replaced objects ONLY AFTER the transaction committed.
        stale = []
        if old_media_keys['video'] and old_media_keys['video'] != lesson.video_key:
            stale.append(old_media_keys['video'])
        if old_media_keys['thumbnail'] and old_media_keys['thumbnail'] != lesson.thumbnail_key:
            stale.append(old_media_keys['thumbnail'])
        current_resource_keys = {r.get('key') for r in lesson.get_resources()}
        for old in old_media_keys['resources']:
            if old not in current_resource_keys:
                stale.append(old)
        if stale:
            delete_keys_safely(stale)
        
        return jsonify({
            "message": "Lesson updated successfully",
            "lesson": lesson.to_dict()
        }), 200
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Failed to update lesson", "error": str(e)}), 500

@course_creation_bp.route("/<int:course_id>/modules/<int:module_id>/lessons/reorder", methods=["PUT"])
@course_ownership_required
def reorder_lessons(course_id, module_id):
    """Reorder lessons in a module"""
    try:
        # Verify module belongs to course
        module = Module.query.filter_by(id=module_id, course_id=course_id).first_or_404()
        
        data = request.get_json()
        lesson_orders = data.get('lesson_orders', [])  # List of {"id": lesson_id, "order": new_order}
        
        for item in lesson_orders:
            lesson = Lesson.query.filter_by(id=item['id'], module_id=module_id).first()
            if lesson:
                lesson.order = item['order']
        
        db.session.commit()
        
        return jsonify({"message": "Lessons reordered successfully"}), 200
        
    except Exception as e:
        db.session.rollback()
        return jsonify({"message": "Failed to reorder lessons", "error": str(e)}), 500

@course_creation_bp.route("/<int:course_id>/modules/<int:module_id>/lessons/<int:lesson_id>", methods=["DELETE"])
@course_ownership_required
def delete_lesson(course_id, module_id, lesson_id):
    """Delete a lesson and all associated data"""
    try:
        logger.debug(f"DELETION - Starting deletion for lesson {lesson_id}")
        
        # Verify lesson belongs to module and course
        lesson = Lesson.query.join(Module).filter(
            Lesson.id == lesson_id,
            Lesson.module_id == module_id,
            Module.course_id == course_id
        ).first_or_404()
        
        logger.debug(f"DELETION - Lesson found: {lesson.title}")
        
        # Delete all related data first to avoid foreign key constraint errors
        
        # 1. Delete lesson completions (includes video progress data)
        logger.debug(f"DELETION - Deleting lesson completions...")
        deleted_completions = LessonCompletion.query.filter_by(lesson_id=lesson_id).delete()
        logger.debug(f"DELETION - Deleted {deleted_completions} lesson completions")
        
        # 2. Delete student notes for this lesson
        logger.debug(f"DELETION - Deleting student notes...")
        deleted_notes = StudentNote.query.filter_by(lesson_id=lesson_id).delete()
        logger.debug(f"DELETION - Deleted {deleted_notes} student notes")
        
        # 3. Update user progress - remove references to this lesson
        logger.debug(f"DELETION - Updating user progress...")
        updated_progress = UserProgress.query.filter_by(current_lesson_id=lesson_id).update({"current_lesson_id": None})
        logger.debug(f"DELETION - Updated {updated_progress} user progress records")
        
        # 4. Delete any quizzes linked to this lesson (and their submissions)
        logger.debug(f"DELETION - Deleting quizzes...")
        quizzes = Quiz.query.filter_by(lesson_id=lesson_id).all()
        logger.debug(f"DELETION - Found {len(quizzes)} quizzes to delete")
        for quiz in quizzes:
            # Delete quiz attempts and their user answers first
            quiz_attempts = QuizAttempt.query.filter_by(quiz_id=quiz.id).all()
            logger.debug(f"DELETION - Found {len(quiz_attempts)} quiz attempts for quiz {quiz.id}")
            for attempt in quiz_attempts:
                # Delete user answers for this attempt
                deleted_answers = UserAnswer.query.filter_by(quiz_attempt_id=attempt.id).delete()
                logger.debug(f"DELETION - Deleted {deleted_answers} user answers for attempt {attempt.id}")
                # Delete the attempt
                db.session.delete(attempt)
            
            # Delete quiz submissions 
            deleted_submissions = Submission.query.filter_by(quiz_id=quiz.id).delete()
            logger.debug(f"DELETION - Deleted {deleted_submissions} quiz submissions for quiz {quiz.id}")
            
            # Delete answers for all questions in this quiz first
            questions = Question.query.filter_by(quiz_id=quiz.id).all()
            for question in questions:
                deleted_answers = Answer.query.filter_by(question_id=question.id).delete()
                logger.debug(f"DELETION - Deleted {deleted_answers} answers for question {question.id}")
            
            # Now delete quiz questions 
            deleted_questions = Question.query.filter_by(quiz_id=quiz.id).delete()
            logger.debug(f"DELETION - Deleted {deleted_questions} questions for quiz {quiz.id}")
            # Delete the quiz itself
            db.session.delete(quiz)
        
        # 5. Delete any assignments linked to this lesson
        logger.debug(f"DELETION - Deleting assignments...")
        assignments = Assignment.query.filter_by(lesson_id=lesson_id).all()
        logger.debug(f"DELETION - Found {len(assignments)} assignments to delete")
        for assignment in assignments:
            # Delete assignment submissions first
            deleted_assignment_subs = AssignmentSubmission.query.filter_by(assignment_id=assignment.id).delete()
            logger.debug(f"DELETION - Deleted {deleted_assignment_subs} assignment submissions for assignment {assignment.id}")
            db.session.delete(assignment)
        
        # Finally, delete the lesson itself
        logger.debug(f"DELETION - Deleting lesson...")
        db.session.delete(lesson)
        db.session.commit()
        logger.debug(f"DELETION - Lesson deleted successfully")
        
        return jsonify({"message": "Lesson deleted successfully"}), 200
        
    except Exception as e:
        logger.debug(f"DELETION ERROR - Exception occurred: {str(e)}")
        import traceback
        traceback.print_exc()
        db.session.rollback()
        return jsonify({"message": "Failed to delete lesson", "error": str(e)}), 500