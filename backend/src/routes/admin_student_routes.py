from ..utils.time_utils import now_local
# admin_student_routes.py - Comprehensive Admin Student Management API

from flask import Blueprint, request, jsonify
from functools import wraps
from flask_jwt_extended import jwt_required, get_jwt_identity
from sqlalchemy import func, or_, and_, desc, asc, case
from datetime import datetime, timedelta
from ..models.user_models import db, User, Role
from ..models.course_application import CourseApplication
from ..models.course_models import (
    Course, Module, Lesson, Enrollment, Quiz, Question, Answer,
    Submission, Assignment, AssignmentSubmission, Project, ProjectSubmission,
    ApplicationWindow
)
from ..models.student_models import (
    LessonCompletion, UserProgress, ModuleProgress, StudentNote,
    StudentBookmark, Certificate, LearningAnalytics
)
from ..services.certificate_service import CertificateService
from ..utils.payment_notifications import send_enrollment_payment_notification
import hashlib
import logging

logger = logging.getLogger(__name__)

admin_student_bp = Blueprint("admin_student_api", __name__, url_prefix="/api/v1/admin/students")


# --- Authorization Decorator ---
def admin_required(f):
    @wraps(f)
    @jwt_required()
    def decorated_function(*args, **kwargs):
        try:
            current_user_id = get_jwt_identity()
            current_user = User.query.get(current_user_id)
            if not current_user:
                return jsonify({"error": "User not found"}), 401
            if not current_user.role or current_user.role.name.lower() != "admin":
                return jsonify({"error": "Admin privileges required"}), 403
            return f(*args, **kwargs)
        except Exception as e:
            logger.error(f"Admin authorization error: {str(e)}")
            return jsonify({"error": "Authorization failed"}), 401
    return decorated_function


# ============================================================
# STUDENT LIST WITH ENRICHED DATA
# ============================================================
@admin_student_bp.route("", methods=["GET"])
@admin_required
def list_students():
    """
    List all students with enriched enrollment, progress, and performance data.
    Supports filtering, searching, sorting, and pagination.
    """
    try:
        page = request.args.get("page", 1, type=int)
        per_page = request.args.get("per_page", 20, type=int)
        search = request.args.get("search", "").strip()
        status_filter = request.args.get("status")  # active, inactive
        course_filter = request.args.get("course_id", type=int)
        enrollment_status = request.args.get("enrollment_status")  # active, completed, terminated
        sort_by = request.args.get("sort_by", "created_at")
        sort_order = request.args.get("sort_order", "desc")
        performance = request.args.get("performance")  # high, medium, low
        date_from = request.args.get("date_from")
        date_to = request.args.get("date_to")
        window_id = request.args.get("window_id")  # cohort filter: int or 'none'

        # Get student role
        student_role = Role.query.filter_by(name="student").first()
        if not student_role:
            return jsonify({"error": "Student role not found"}), 500

        # Base query for students
        query = User.query.filter(User.role_id == student_role.id)

        # Search filter
        if search:
            pattern = f"%{search}%"
            query = query.filter(
                or_(
                    User.username.ilike(pattern),
                    User.email.ilike(pattern),
                    User.first_name.ilike(pattern),
                    User.last_name.ilike(pattern)
                )
            )

        # Status filter
        if status_filter == "active":
            query = query.filter(User.is_active == True)
        elif status_filter == "inactive":
            query = query.filter(User.is_active == False)

        # Course filter - only students enrolled in a specific course
        if course_filter:
            query = query.filter(
                User.id.in_(
                    db.session.query(Enrollment.student_id).filter(
                        Enrollment.course_id == course_filter
                    )
                )
            )

        # Enrollment status filter
        if enrollment_status:
            query = query.filter(
                User.id.in_(
                    db.session.query(Enrollment.student_id).filter(
                        Enrollment.status == enrollment_status
                    )
                )
            )

        # Cohort (application window) filter
        if window_id is not None:
            if window_id == "none":
                # Students enrolled without any cohort (optionally scoped to a course)
                conds = [Enrollment.application_window_id == None]
                if course_filter:
                    conds.append(Enrollment.course_id == course_filter)
                query = query.filter(
                    User.id.in_(db.session.query(Enrollment.student_id).filter(*conds))
                )
            else:
                try:
                    wid = int(window_id)
                    query = query.filter(
                        User.id.in_(
                            db.session.query(Enrollment.student_id).filter(
                                Enrollment.application_window_id == wid
                            )
                        )
                    )
                except ValueError:
                    pass

        # Date range filter
        if date_from:
            try:
                query = query.filter(User.created_at >= datetime.fromisoformat(date_from))
            except ValueError:
                pass
        if date_to:
            try:
                query = query.filter(User.created_at <= datetime.fromisoformat(date_to))
            except ValueError:
                pass

        # Sorting
        sort_map = {
            "username": User.username,
            "email": User.email,
            "created_at": User.created_at,
            "last_activity": User.last_activity,
            "last_login": User.last_login,
        }
        order_col = sort_map.get(sort_by, User.created_at)
        query = query.order_by(order_col.desc() if sort_order == "desc" else order_col.asc())

        # Paginate
        paginated = query.paginate(page=page, per_page=per_page, error_out=False)
        students = paginated.items

        # Enrich student data with enrollment/progress info
        student_list = []
        for student in students:
            enrollments = Enrollment.query.filter_by(student_id=student.id).all()

            # Recompute progress from the published course for every enrollment
            # so the list never shows a stale 100% (e.g. after new modules or
            # assessments were published).
            from ..services.enrollment_progress_service import EnrollmentProgressService
            for enr in enrollments:
                EnrollmentProgressService.sync_enrollment(enr, commit=False)
            db.session.commit()

            total_enrollments = len(enrollments)
            active_enrollments = sum(1 for e in enrollments if e.status == "active")
            completed_enrollments = sum(1 for e in enrollments if e.status == "completed")

            cohort_enrollment = None
            if course_filter or window_id is not None:
                cohort_query = Enrollment.query.filter_by(student_id=student.id)
                if course_filter:
                    cohort_query = cohort_query.filter(Enrollment.course_id == course_filter)
                if window_id == "none":
                    cohort_query = cohort_query.filter(Enrollment.application_window_id.is_(None))
                elif window_id is not None:
                    try:
                        cohort_query = cohort_query.filter(Enrollment.application_window_id == int(window_id))
                    except (TypeError, ValueError):
                        pass
                cohort_enrollment = cohort_query.order_by(Enrollment.enrollment_date.desc()).first()

            cohort_window = cohort_enrollment.application_window if cohort_enrollment else None
            cohort_status = cohort_window.compute_status() if cohort_window else None
            cohort_label = None
            if cohort_enrollment:
                # The linked ApplicationWindow is the authoritative cohort identity;
                # prefer its label over a possibly stale value stored on the enrollment.
                cohort_label = (
                    (cohort_window.cohort_label if cohort_window and cohort_window.cohort_label else None)
                    or cohort_enrollment.cohort_label
                )
            
            # Calculate average progress
            avg_progress = 0.0
            if enrollments:
                total_progress = sum(e.progress or 0 for e in enrollments)
                avg_progress = round(total_progress / total_enrollments * 100, 1)

            # Get completed lessons count
            lessons_completed = LessonCompletion.query.filter_by(
                student_id=student.id, completed=True
            ).count()

            # Get quiz submissions count
            quiz_submissions = Submission.query.filter_by(student_id=student.id).count()

            # Get certificates count
            certificates = Certificate.query.filter_by(student_id=student.id).count()

            # Calculate average score from module progress (uses cumulative_score)
            module_progresses = ModuleProgress.query.filter_by(student_id=student.id).all()
            avg_score = 0.0
            if module_progresses:
                scores = [mp.cumulative_score or 0 for mp in module_progresses if mp.cumulative_score is not None]
                avg_score = round(sum(scores) / len(scores), 1) if scores else 0.0

            # Days since last activity (timestamps are stored in local time)
            days_inactive = None
            if student.last_activity:
                days_inactive = max((now_local() - student.last_activity).days, 0)

            # Resolve phone: prefer User.phone_number, fall back to CourseApplication.phone
            phone_number = getattr(student, 'phone_number', None)
            whatsapp_number = None
            # Find linked application: first via enrollment application_id, then by email match
            app = CourseApplication.query.join(
                Enrollment, Enrollment.application_id == CourseApplication.id
            ).filter(Enrollment.student_id == student.id).order_by(
                CourseApplication.id.desc()
            ).first()
            if not app:
                app = CourseApplication.query.filter(
                    CourseApplication.email == student.email
                ).order_by(CourseApplication.id.desc()).first()
            if not phone_number:
                if app:
                    phone_number = app.phone
                    whatsapp_number = app.whatsapp_number
            else:
                if app:
                    whatsapp_number = app.whatsapp_number

            student_data = {
                **student.to_dict(),
                "phone_number": phone_number,
                "whatsapp_number": whatsapp_number,
                "enrollment_summary": {
                    "total": total_enrollments,
                    "active": active_enrollments,
                    "completed": completed_enrollments,
                    "terminated": sum(1 for e in enrollments if e.status == "terminated"),
                },
                "progress_summary": {
                    "avg_progress": avg_progress,
                    "avg_score": avg_score,
                    "lessons_completed": lessons_completed,
                    "quiz_submissions": quiz_submissions,
                    "certificates": certificates,
                },
                "cohort_enrollment": {
                    "enrollment_id": cohort_enrollment.id if cohort_enrollment else None,
                    "course_id": cohort_enrollment.course_id if cohort_enrollment else None,
                    "application_window_id": cohort_enrollment.application_window_id if cohort_enrollment else None,
                    "cohort_label": cohort_label,
                    "cohort_status": cohort_status,
                    "cohort_reason": cohort_window.compute_status() if cohort_window else None,
                    "enrollment_status": cohort_enrollment.status if cohort_enrollment else None,
                    "enrollment_date": cohort_enrollment.enrollment_date.isoformat() if cohort_enrollment and cohort_enrollment.enrollment_date else None,
                    "payment_status": cohort_enrollment.payment_status if cohort_enrollment else None,
                    "payment_verified": cohort_enrollment.payment_verified if cohort_enrollment else None,
                    "progress": cohort_enrollment.progress if cohort_enrollment else None,
                    "migrated_from_window_id": cohort_enrollment.migrated_from_window_id if cohort_enrollment else None,
                    "migration_state": "migrated_in" if cohort_enrollment and cohort_enrollment.migrated_from_window_id else "direct",
                    "is_closed_cohort": cohort_status == "closed" if cohort_status else False,
                },
                "migrated_from_window_id": cohort_enrollment.migrated_from_window_id if cohort_enrollment else None,
                "activity": {
                    "last_login": student.last_login.isoformat() if student.last_login else None,
                    "last_activity": student.last_activity.isoformat() if student.last_activity else None,
                    "days_inactive": days_inactive,
                }
            }
            
            # Performance classification
            if avg_score >= 80:
                student_data["performance_level"] = "high"
            elif avg_score >= 50:
                student_data["performance_level"] = "medium"
            else:
                student_data["performance_level"] = "low"

            student_list.append(student_data)

        # Apply performance filter on enriched data (post-query)
        if performance:
            student_list = [s for s in student_list if s.get("performance_level") == performance]

        # Summary statistics
        total_students = User.query.filter(User.role_id == student_role.id).count()
        active_students = User.query.filter(User.role_id == student_role.id, User.is_active == True).count()
        
        seven_days_ago = now_local() - timedelta(days=7)
        recently_active = User.query.filter(
            User.role_id == student_role.id,
            User.last_activity >= seven_days_ago
        ).count()

        return jsonify({
            "students": student_list,
            "pagination": {
                "current_page": paginated.page,
                "per_page": paginated.per_page,
                "total_pages": paginated.pages,
                "total_items": paginated.total,
                "has_next": paginated.has_next,
                "has_prev": paginated.has_prev,
            },
            "summary": {
                "total_students": total_students,
                "active_students": active_students,
                # Accounts flagged inactive/deactivated by an admin
                "deactivated_students": total_students - active_students,
                # Students with no recorded activity in the last 7 days
                "inactive_students": total_students - recently_active,
                "recently_active_7d": recently_active,
            }
        }), 200

    except Exception as e:
        logger.error(f"Error listing students: {str(e)}", exc_info=True)
        return jsonify({"error": "Failed to retrieve students"}), 500


# ============================================================
# STUDENT DETAIL VIEW
# ============================================================
@admin_student_bp.route("/<int:student_id>", methods=["GET"])
@admin_required
def get_student_detail(student_id):
    """Get comprehensive student detail including all enrollments, progress, and analytics."""
    try:
        student = User.query.get_or_404(student_id)
        
        # Verify this is a student
        if not student.role or student.role.name.lower() != "student":
            return jsonify({"error": "User is not a student"}), 400

        student_data = student.to_dict()

        # Resolve phone: prefer User.phone_number, fall back to CourseApplication.phone
        resolved_phone = student.phone_number
        resolved_whatsapp = None
        detail_app = CourseApplication.query.join(
            Enrollment, Enrollment.application_id == CourseApplication.id
        ).filter(Enrollment.student_id == student_id).order_by(
            CourseApplication.id.desc()
        ).first()
        if not detail_app:
            detail_app = CourseApplication.query.filter(
                CourseApplication.email == student.email
            ).order_by(CourseApplication.id.desc()).first()
        if not resolved_phone and detail_app:
            resolved_phone = detail_app.phone
            resolved_whatsapp = detail_app.whatsapp_number
        elif detail_app:
            resolved_whatsapp = detail_app.whatsapp_number
        student_data["phone_number"] = resolved_phone
        student_data["whatsapp_number"] = resolved_whatsapp

        # --- Enrollments with course details ---
        enrollments = Enrollment.query.filter_by(student_id=student_id).all()
        from ..services.enrollment_progress_service import EnrollmentProgressService
        for enrollment in enrollments:
            # Recompute from the published course so the detail view never
            # shows a stale 100%.
            EnrollmentProgressService.sync_enrollment(enrollment, commit=False)
        db.session.commit()

        enrollment_details = []
        for enrollment in enrollments:
            course = enrollment.course
            e_data = enrollment.to_dict()
            
            # Get module progress for this enrollment
            module_progresses = ModuleProgress.query.filter_by(
                student_id=student_id,
                enrollment_id=enrollment.id
            ).all()
            
            e_data["module_progress"] = []
            for mp in module_progresses:
                module = Module.query.get(mp.module_id)
                e_data["module_progress"].append({
                    "module_id": mp.module_id,
                    "module_title": module.title if module else "Unknown",
                    "module_score": mp.cumulative_score,
                    "is_completed": mp.status == "completed",
                    "completed_at": mp.completed_at.isoformat() if mp.completed_at else None,
                })
            
            # Count lessons completed for this course (published modules only)
            counts = EnrollmentProgressService.get_progress_counts(
                student_id, enrollment.course_id, enrollment
            )
            
            e_data["lessons_completed"] = counts["completed_lessons"]
            e_data["total_lessons"] = counts["total_lessons"]
            e_data["completed_modules"] = counts["completed_modules"]
            e_data["total_modules"] = counts["total_modules"]
            e_data["released_module_count"] = counts["released_modules"]
            
            enrollment_details.append(e_data)

        # --- Quiz Performance ---
        quiz_submissions = Submission.query.filter_by(student_id=student_id).all()
        quiz_perf = []
        for sub in quiz_submissions:
            quiz = Quiz.query.get(sub.quiz_id) if sub.quiz_id else None
            quiz_perf.append({
                "id": sub.id,
                "quiz_id": sub.quiz_id,
                "quiz_title": quiz.title if quiz else "Unknown",
                "score": sub.score,
                "max_score": sub.max_score if hasattr(sub, 'max_score') else None,
                "submitted_at": sub.submitted_at.isoformat() if hasattr(sub, 'submitted_at') and sub.submitted_at else None,
                "created_at": sub.created_at.isoformat() if hasattr(sub, 'created_at') and sub.created_at else None,
            })

        # --- Certificates ---
        certificates = Certificate.query.filter_by(student_id=student_id).all()
        cert_list = []
        for cert in certificates:
            course = Course.query.get(cert.course_id)
            cert_list.append({
                "id": cert.id,
                "course_id": cert.course_id,
                "course_title": course.title if course else "Unknown",
                "issued_at": cert.issued_at.isoformat() if hasattr(cert, 'issued_at') and cert.issued_at else None,
                "created_at": cert.created_at.isoformat() if hasattr(cert, 'created_at') and cert.created_at else None,
                "certificate_url": cert.certificate_url if hasattr(cert, 'certificate_url') else None,
            })

        # --- Learning Analytics ---
        analytics = LearningAnalytics.query.filter_by(student_id=student_id).first()
        analytics_data = None
        if analytics:
            analytics_data = {
                "total_time_spent": analytics.total_time_spent if hasattr(analytics, 'total_time_spent') else 0,
                "avg_session_duration": analytics.avg_session_duration if hasattr(analytics, 'avg_session_duration') else 0,
                "login_count": analytics.login_count if hasattr(analytics, 'login_count') else 0,
            }

        # --- Achievement Data ---
        try:
            from ..models.achievement_models import UserAchievement, LearningStreak, StudentPoints
            achievements = UserAchievement.query.filter_by(user_id=student_id).count()
            streak = LearningStreak.query.filter_by(user_id=student_id).first()
            points = StudentPoints.query.filter_by(user_id=student_id).first()
            achievement_data = {
                "total_achievements": achievements,
                "current_streak": streak.current_streak if streak and hasattr(streak, 'current_streak') else 0,
                "longest_streak": streak.longest_streak if streak and hasattr(streak, 'longest_streak') else 0,
                "total_points": points.total_points if points and hasattr(points, 'total_points') else 0,
            }
        except (ImportError, Exception):
            achievement_data = {"total_achievements": 0, "current_streak": 0, "longest_streak": 0, "total_points": 0}

        # --- Notes & Bookmarks count ---
        notes_count = StudentNote.query.filter_by(student_id=student_id).count()
        bookmarks_count = StudentBookmark.query.filter_by(student_id=student_id).count()

        return jsonify({
            "student": student_data,
            "enrollments": enrollment_details,
            "quiz_performance": quiz_perf,
            "certificates": cert_list,
            "analytics": analytics_data,
            "achievements": achievement_data,
            "study_materials": {
                "notes_count": notes_count,
                "bookmarks_count": bookmarks_count,
            },
            "account_info": {
                "created_at": student.created_at.isoformat() if student.created_at else None,
                "last_login": student.last_login.isoformat() if student.last_login else None,
                "last_activity": student.last_activity.isoformat() if student.last_activity else None,
                "days_inactive": student.get_days_since_last_activity(),
                "is_active": student.is_active,
            }
        }), 200

    except Exception as e:
        logger.error(f"Error getting student detail {student_id}: {str(e)}", exc_info=True)
        return jsonify({"error": "Failed to retrieve student details"}), 500


# ============================================================
# STUDENT ENROLLMENTS MANAGEMENT
# ============================================================
@admin_student_bp.route("/<int:student_id>/enrollments", methods=["GET"])
@admin_required
def get_student_enrollments(student_id):
    """Get all enrollments for a specific student with detailed info."""
    try:
        student = User.query.get_or_404(student_id)
        enrollments = Enrollment.query.filter_by(student_id=student_id).order_by(
            Enrollment.enrollment_date.desc()
        ).all()

        return jsonify({
            "student": {"id": student.id, "username": student.username, "full_name": student.full_name},
            "enrollments": [e.to_dict() for e in enrollments],
            "total": len(enrollments),
        }), 200

    except Exception as e:
        logger.error(f"Error getting enrollments for student {student_id}: {str(e)}")
        return jsonify({"error": "Failed to retrieve enrollments"}), 500


@admin_student_bp.route("/<int:student_id>/enroll", methods=["POST"])
@admin_required
def enroll_student(student_id):
    """Admin enrolls a student into a course."""
    try:
        student = User.query.get_or_404(student_id)
        if not student.role or student.role.name.lower() != "student":
            return jsonify({"error": "User is not a student"}), 400

        data = request.get_json()
        course_id = data.get("course_id")
        if not course_id:
            return jsonify({"error": "course_id is required"}), 400

        course = Course.query.get_or_404(course_id)

        # Check for existing active enrollment
        existing = Enrollment.query.filter_by(
            student_id=student_id, course_id=course_id, status="active"
        ).first()
        if existing:
            return jsonify({"error": "Student is already enrolled in this course"}), 409

        enrollment = Enrollment(
            student_id=student_id,
            course_id=course_id,
            status="active",
            payment_status=data.get("payment_status", "not_required"),
            payment_verified=data.get("payment_verified", True),
            cohort_label=data.get("cohort_label"),
        )
        db.session.add(enrollment)
        db.session.commit()

        logger.info(f"Admin enrolled student {student.username} in course {course.title}")
        return jsonify({
            "message": f"Student enrolled in '{course.title}' successfully",
            "enrollment": enrollment.to_dict()
        }), 201

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error enrolling student {student_id}: {str(e)}")
        return jsonify({"error": "Failed to enroll student"}), 500


@admin_student_bp.route("/<int:student_id>/enrollments/<int:enrollment_id>", methods=["PUT"])
@admin_required
def update_enrollment(student_id, enrollment_id):
    """Update enrollment status (terminate, reactivate, complete, suspend)."""
    try:
        enrollment = Enrollment.query.filter_by(
            id=enrollment_id, student_id=student_id
        ).first_or_404()

        data = request.get_json()
        action = data.get("action")  # terminate, reactivate, complete, suspend

        current_user_id = get_jwt_identity()

        if action == "terminate":
            enrollment.status = "terminated"
            enrollment.terminated_at = now_local()
            enrollment.terminated_by = current_user_id
            enrollment.termination_reason = data.get("reason", "Terminated by admin")
        elif action == "reactivate":
            enrollment.status = "active"
            enrollment.terminated_at = None
            enrollment.terminated_by = None
            enrollment.termination_reason = None
        elif action == "complete":
            enrollment.status = "completed"
            enrollment.completed_at = now_local()
            enrollment.progress = 1.0
        elif action == "suspend":
            enrollment.status = "suspended"
        elif action == "update_payment":
            enrollment.payment_status = data.get("payment_status", enrollment.payment_status)
            enrollment.payment_verified = data.get("payment_verified", enrollment.payment_verified)
            
            # Store the actual amount paid if provided (for accurate payment slips/notifications)
            payment_amount = data.get("amount_paid")
            if payment_amount is not None:
                enrollment.amount_paid = float(payment_amount)
            payment_curr = data.get("payment_currency")
            if payment_curr:
                enrollment.payment_currency = payment_curr
            
            # If amount_paid was not explicitly provided but payment is 'completed',
            # auto-populate from the cohort's effective price for record-keeping
            if payment_amount is None and enrollment.payment_status == 'completed' and enrollment.amount_paid is None:
                window = enrollment.application_window
                if window:
                    enrollment.amount_paid = window.get_effective_price()
                    enrollment.payment_currency = window.get_effective_currency()
                elif enrollment.course:
                    enrollment.amount_paid = enrollment.course.price or 0
                    enrollment.payment_currency = enrollment.course.currency or 'USD'
            
            if enrollment.payment_verified and not enrollment.payment_verified_at:
                enrollment.payment_verified_at = now_local()
                enrollment.payment_verified_by = current_user_id
                # Generate a unique verification hash for public QR code verification
                if not enrollment.payment_verification_hash:
                    student = enrollment.student
                    student_name = student.full_name or f"student_{enrollment.student_id}" if student else f"student_{enrollment.student_id}"
                    receipt = f"RCP-{datetime.utcnow().strftime('%Y%m%d')}-{enrollment.id}"
                    hash_raw = f"{enrollment.id}-{student_name}-{receipt}"
                    enrollment.payment_verification_hash = hashlib.sha256(hash_raw.encode()).hexdigest()[:16]
        else:
            return jsonify({
                "error": "Invalid action",
                "valid_actions": ["terminate", "reactivate", "complete", "suspend", "update_payment"]
            }), 400

        db.session.commit()
        logger.info(f"Enrollment {enrollment_id} updated: {action}")

        # ──── Send payment notification if payment was set to 'completed' ────
        if action == "update_payment" and enrollment.payment_status == 'completed':
            try:
                send_enrollment_payment_notification(
                    enrollment=enrollment,
                    payment_status='completed',
                    notes=data.get('reason') or 'Payment verified by admin'
                )
                logger.info(f"✅ Payment notification sent for enrollment #{enrollment_id}")
            except Exception as notif_err:
                logger.warning(f"⚠️ Failed to send payment notification for enrollment #{enrollment_id}: {notif_err}")
        # ────────────────────────────────────────────────────────────────────────

        return jsonify({
            "message": f"Enrollment {action} successful",
            "enrollment": enrollment.to_dict()
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error updating enrollment {enrollment_id}: {str(e)}")
        return jsonify({"error": "Failed to update enrollment"}), 500


@admin_student_bp.route("/<int:student_id>/enrollments/<int:enrollment_id>", methods=["DELETE"])
@admin_required
def remove_enrollment(student_id, enrollment_id):
    """Remove a student enrollment and all associated progress data."""
    try:
        enrollment = Enrollment.query.filter_by(
            id=enrollment_id, student_id=student_id
        ).first_or_404()

        course_title = enrollment.course.title if enrollment.course else "Unknown"

        # Centralized cleanup: ModuleProgress + LessonCompletion +
        # QuizAttempt + AssignmentSubmission + ProjectSubmission for
        # this enrollment's course (flush only — commit below)
        from ..services.enrollment_progress_service import EnrollmentProgressService
        deleted = EnrollmentProgressService.cleanup_enrollment_progress(
            student_id=student_id,
            course_id=enrollment.course_id,
            enrollment_id=enrollment_id
        )

        db.session.delete(enrollment)
        db.session.commit()

        logger.info(
            f"Enrollment {enrollment_id} removed for student {student_id} "
            f"(cleaned: {deleted})"
        )
        return jsonify({
            "message": f"Enrollment in '{course_title}' removed successfully"
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error removing enrollment {enrollment_id}: {str(e)}")
        return jsonify({"error": "Failed to remove enrollment"}), 500


# ============================================================
# BULK ENROLLMENT
# ============================================================
@admin_student_bp.route("/bulk-enroll", methods=["POST"])
@admin_required
def bulk_enroll_students():
    """Bulk enroll multiple students into a course."""
    try:
        data = request.get_json()
        student_ids = data.get("student_ids", [])
        course_id = data.get("course_id")

        if not student_ids or not course_id:
            return jsonify({"error": "student_ids and course_id are required"}), 400

        if len(student_ids) > 200:
            return jsonify({"error": "Cannot enroll more than 200 students at once"}), 400

        course = Course.query.get_or_404(course_id)
        
        enrolled = 0
        skipped = 0
        errors = []

        for sid in student_ids:
            student = User.query.get(sid)
            if not student:
                errors.append(f"Student {sid} not found")
                continue
            if not student.role or student.role.name.lower() != "student":
                errors.append(f"User {sid} ({student.username}) is not a student")
                continue

            existing = Enrollment.query.filter_by(
                student_id=sid, course_id=course_id, status="active"
            ).first()
            if existing:
                skipped += 1
                continue

            enrollment = Enrollment(
                student_id=sid,
                course_id=course_id,
                status="active",
                payment_status=data.get("payment_status", "not_required"),
                payment_verified=data.get("payment_verified", True),
                cohort_label=data.get("cohort_label"),
            )
            db.session.add(enrollment)
            enrolled += 1

        db.session.commit()

        return jsonify({
            "message": f"Bulk enrollment completed",
            "enrolled": enrolled,
            "skipped": skipped,
            "errors": errors,
            "course": course.title,
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error in bulk enrollment: {str(e)}")
        return jsonify({"error": "Bulk enrollment failed"}), 500


# ============================================================
# RESET STUDENT PROGRESS
# ============================================================
@admin_student_bp.route("/<int:student_id>/reset-progress", methods=["POST"])
@admin_required
def reset_student_progress(student_id):
    """Reset student's progress for a specific course or all courses."""
    try:
        student = User.query.get_or_404(student_id)
        data = request.get_json() or {}
        course_id = data.get("course_id")  # Optional: reset for specific course
        reset_type = data.get("reset_type", "progress")  # progress, full

        if course_id:
            # Reset for specific course
            course = Course.query.get_or_404(course_id)
            enrollment = Enrollment.query.filter_by(
                student_id=student_id, course_id=course_id
            ).first()
            
            if not enrollment:
                return jsonify({"error": "Student not enrolled in this course"}), 404

            # Reset module progress
            ModuleProgress.query.filter_by(
                student_id=student_id, enrollment_id=enrollment.id
            ).delete()

            # Reset lesson completions
            course_lessons = Lesson.query.join(Module).filter(
                Module.course_id == course_id
            ).all()
            lesson_ids = [l.id for l in course_lessons]
            if lesson_ids:
                LessonCompletion.query.filter(
                    LessonCompletion.student_id == student_id,
                    LessonCompletion.lesson_id.in_(lesson_ids)
                ).delete(synchronize_session='fetch')

            # Reset enrollment progress
            enrollment.progress = 0.0
            enrollment.completed_at = None
            if enrollment.status == "completed":
                enrollment.status = "active"

            if reset_type == "full":
                # Also reset quiz submissions
                course_quizzes = Quiz.query.filter(
                    or_(
                        Quiz.course_id == course_id,
                        Quiz.module_id.in_(
                            db.session.query(Module.id).filter(Module.course_id == course_id)
                        )
                    )
                ).all()
                quiz_ids = [q.id for q in course_quizzes]
                if quiz_ids:
                    Submission.query.filter(
                        Submission.student_id == student_id,
                        Submission.quiz_id.in_(quiz_ids)
                    ).delete(synchronize_session='fetch')
                
                # Reset certificates for this course
                Certificate.query.filter_by(
                    student_id=student_id, course_id=course_id
                ).delete()

            db.session.commit()
            return jsonify({
                "message": f"Progress reset for '{course.title}'",
                "reset_type": reset_type,
                "course": course.title
            }), 200
        else:
            # Reset all progress
            ModuleProgress.query.filter_by(student_id=student_id).delete()
            LessonCompletion.query.filter_by(student_id=student_id).delete()
            UserProgress.query.filter_by(user_id=student_id).delete()

            # Reset all enrollments progress
            enrollments = Enrollment.query.filter_by(student_id=student_id).all()
            for e in enrollments:
                e.progress = 0.0
                e.completed_at = None
                if e.status == "completed":
                    e.status = "active"

            if reset_type == "full":
                Submission.query.filter_by(student_id=student_id).delete()
                Certificate.query.filter_by(student_id=student_id).delete()
                StudentNote.query.filter_by(student_id=student_id).delete()
                StudentBookmark.query.filter_by(student_id=student_id).delete()

            db.session.commit()
            return jsonify({
                "message": "All progress reset successfully",
                "reset_type": reset_type,
            }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error resetting progress for student {student_id}: {str(e)}")
        return jsonify({"error": "Failed to reset progress"}), 500


# ============================================================
# STUDENT PERFORMANCE REPORT
# ============================================================
@admin_student_bp.route("/performance-report", methods=["GET"])
@admin_required
def student_performance_report():
    """Get aggregated student performance analytics."""
    try:
        course_id = request.args.get("course_id", type=int)
        period = request.args.get("period", "30d")  # 7d, 30d, 90d, all

        # Period calculation
        period_map = {
            "7d": timedelta(days=7),
            "30d": timedelta(days=30),
            "90d": timedelta(days=90),
        }
        start_date = None
        if period in period_map:
            start_date = datetime.utcnow() - period_map[period]

        student_role = Role.query.filter_by(name="student").first()
        if not student_role:
            return jsonify({"error": "Student role not found"}), 500

        # Total students
        total_students = User.query.filter(User.role_id == student_role.id).count()

        # Enrollment statistics
        enrollment_query = Enrollment.query
        if course_id:
            enrollment_query = enrollment_query.filter(Enrollment.course_id == course_id)
        if start_date:
            enrollment_query = enrollment_query.filter(Enrollment.enrollment_date >= start_date)

        total_enrollments = enrollment_query.count()
        active_enrollments = enrollment_query.filter(Enrollment.status == "active").count()
        completed_enrollments = enrollment_query.filter(Enrollment.status == "completed").count()
        terminated_enrollments = enrollment_query.filter(Enrollment.status == "terminated").count()

        # Average progress
        avg_progress = db.session.query(
            func.avg(Enrollment.progress)
        ).filter(
            Enrollment.status == "active"
        )
        if course_id:
            avg_progress = avg_progress.filter(Enrollment.course_id == course_id)
        avg_progress_val = avg_progress.scalar() or 0
        avg_progress_pct = round(float(avg_progress_val) * 100, 1)

        # Completion rate
        completion_rate = round(
            (completed_enrollments / total_enrollments * 100) if total_enrollments > 0 else 0, 1
        )

        # Lesson completion stats
        lesson_completions = LessonCompletion.query.filter(LessonCompletion.completed == True)
        if start_date:
            lesson_completions = lesson_completions.filter(LessonCompletion.completed_at >= start_date)
        total_lesson_completions = lesson_completions.count()

        # Top performing students (by average module score)
        top_students_query = db.session.query(
            User.id,
            User.username,
            User.first_name,
            User.last_name,
            User.email,
            func.avg(ModuleProgress.cumulative_score).label("avg_score"),
            func.count(ModuleProgress.id).label("modules_completed"),
        ).join(
            ModuleProgress, ModuleProgress.student_id == User.id
        ).filter(
            User.role_id == student_role.id,
            ModuleProgress.cumulative_score.isnot(None)
        ).group_by(User.id, User.username, User.first_name, User.last_name, User.email
        ).order_by(desc("avg_score")).limit(10).all()

        top_students = [{
            "id": s.id,
            "username": s.username,
            "full_name": f"{s.first_name or ''} {s.last_name or ''}".strip() or s.username,
            "email": s.email,
            "avg_score": round(float(s.avg_score), 1),
            "modules_completed": s.modules_completed,
        } for s in top_students_query]

        # Students needing attention (low progress, active enrollment)
        at_risk_query = db.session.query(
            User.id,
            User.username,
            User.first_name,
            User.last_name,
            User.email,
            Enrollment.progress,
            Course.title.label("course_title"),
            Enrollment.enrollment_date,
        ).join(
            Enrollment, Enrollment.student_id == User.id
        ).join(
            Course, Course.id == Enrollment.course_id
        ).filter(
            User.role_id == student_role.id,
            Enrollment.status == "active",
            Enrollment.progress < 0.2,
        ).order_by(Enrollment.enrollment_date.asc()).limit(20).all()

        at_risk = [{
            "id": s.id,
            "username": s.username,
            "full_name": f"{s.first_name or ''} {s.last_name or ''}".strip() or s.username,
            "email": s.email,
            "progress": round(float(s.progress or 0) * 100, 1),
            "course_title": s.course_title,
            "enrolled_since": s.enrollment_date.isoformat() if s.enrollment_date else None,
        } for s in at_risk_query]

        # Course-wise performance
        course_performance = db.session.query(
            Course.id,
            Course.title,
            func.count(Enrollment.id).label("enrolled"),
            func.sum(case((Enrollment.status == "completed", 1), else_=0)).label("completed"),
            func.avg(Enrollment.progress).label("avg_progress"),
        ).join(
            Enrollment, Enrollment.course_id == Course.id
        ).group_by(Course.id, Course.title).all()

        courses_perf = [{
            "course_id": c.id,
            "course_title": c.title,
            "enrolled": c.enrolled,
            "completed": int(c.completed or 0),
            "avg_progress": round(float(c.avg_progress or 0) * 100, 1),
            "completion_rate": round(int(c.completed or 0) / c.enrolled * 100, 1) if c.enrolled > 0 else 0,
        } for c in course_performance]

        return jsonify({
            "overview": {
                "total_students": total_students,
                "total_enrollments": total_enrollments,
                "active_enrollments": active_enrollments,
                "completed_enrollments": completed_enrollments,
                "terminated_enrollments": terminated_enrollments,
                "avg_progress": avg_progress_pct,
                "completion_rate": completion_rate,
                "total_lesson_completions": total_lesson_completions,
            },
            "top_students": top_students,
            "at_risk_students": at_risk,
            "course_performance": courses_perf,
            "period": period,
        }), 200

    except Exception as e:
        logger.error(f"Error generating performance report: {str(e)}", exc_info=True)
        return jsonify({"error": "Failed to generate performance report"}), 500


# ============================================================
# STUDENT STATS SUMMARY
# ============================================================
@admin_student_bp.route("/stats", methods=["GET"])
@admin_required
def student_stats():
    """Quick student statistics for dashboard cards."""
    try:
        student_role = Role.query.filter_by(name="student").first()
        if not student_role:
            return jsonify({"error": "Student role not found"}), 500

        total = User.query.filter(User.role_id == student_role.id).count()
        active = User.query.filter(User.role_id == student_role.id, User.is_active == True).count()

        seven_days_ago = now_local() - timedelta(days=7)
        thirty_days_ago = now_local() - timedelta(days=30)

        new_7d = User.query.filter(
            User.role_id == student_role.id,
            User.created_at >= seven_days_ago
        ).count()
        new_30d = User.query.filter(
            User.role_id == student_role.id,
            User.created_at >= thirty_days_ago
        ).count()

        active_7d = User.query.filter(
            User.role_id == student_role.id,
            User.last_activity >= seven_days_ago
        ).count()

        total_enrollments = Enrollment.query.count()
        active_enrollments = Enrollment.query.filter_by(status="active").count()
        completed_enrollments = Enrollment.query.filter_by(status="completed").count()

        total_certificates = Certificate.query.count()
        total_lesson_completions = LessonCompletion.query.filter_by(completed=True).count()

        return jsonify({
            "total_students": total,
            "active_students": active,
            # Accounts deactivated by an admin (is_active == False)
            "deactivated_students": total - active,
            # Students with no activity recorded in the last 7 days
            "inactive_students": total - active_7d,
            "new_students_7d": new_7d,
            "new_students_30d": new_30d,
            "active_last_7d": active_7d,
            "enrollment_stats": {
                "total": total_enrollments,
                "active": active_enrollments,
                "completed": completed_enrollments,
            },
            "achievement_stats": {
                "certificates_issued": total_certificates,
                "lessons_completed": total_lesson_completions,
            }
        }), 200

    except Exception as e:
        logger.error(f"Error getting student stats: {str(e)}")
        return jsonify({"error": "Failed to get student stats"}), 500


# ============================================================
# TOGGLE STUDENT ACCOUNT STATUS
# ============================================================
@admin_student_bp.route("/<int:student_id>/toggle-status", methods=["POST"])
@admin_required
def toggle_student_status(student_id):
    """Activate or deactivate a student account."""
    try:
        student = User.query.get_or_404(student_id)
        student.is_active = not student.is_active
        db.session.commit()

        status = "activated" if student.is_active else "deactivated"
        logger.info(f"Student {student.username} {status} by admin")
        return jsonify({
            "message": f"Student {status} successfully",
            "is_active": student.is_active
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error toggling student status {student_id}: {str(e)}")
        return jsonify({"error": "Failed to toggle student status"}), 500


# ============================================================
# BULK STUDENT ACTIONS
# ============================================================
@admin_student_bp.route("/bulk-action", methods=["POST"])
@admin_required
def bulk_student_action():
    """Perform bulk actions on multiple students."""
    try:
        data = request.get_json()
        student_ids = data.get("student_ids", [])
        action = data.get("action")

        if not student_ids:
            return jsonify({"error": "No student IDs provided"}), 400
        if not action:
            return jsonify({"error": "No action specified"}), 400
        if len(student_ids) > 200:
            return jsonify({"error": "Cannot process more than 200 students at once"}), 400

        current_user_id = get_jwt_identity()
        affected = 0
        errors = []

        if action == "activate":
            students = User.query.filter(User.id.in_(student_ids), User.is_active == False).all()
            for s in students:
                s.is_active = True
                affected += 1

        elif action == "deactivate":
            students = User.query.filter(User.id.in_(student_ids), User.is_active == True).all()
            for s in students:
                s.is_active = False
                affected += 1

        elif action == "enroll":
            course_id = data.get("course_id")
            if not course_id:
                return jsonify({"error": "course_id required for enroll action"}), 400
            course = Course.query.get_or_404(course_id)
            for sid in student_ids:
                existing = Enrollment.query.filter_by(
                    student_id=sid, course_id=course_id, status="active"
                ).first()
                if existing:
                    continue
                enrollment = Enrollment(
                    student_id=sid, course_id=course_id, status="active",
                    payment_status="not_required", payment_verified=True
                )
                db.session.add(enrollment)
                affected += 1

        elif action == "unenroll":
            course_id = data.get("course_id")
            if not course_id:
                return jsonify({"error": "course_id required for unenroll action"}), 400
            enrollments = Enrollment.query.filter(
                Enrollment.student_id.in_(student_ids),
                Enrollment.course_id == course_id,
                Enrollment.status == "active"
            ).all()
            for e in enrollments:
                e.status = "terminated"
                e.terminated_at = now_local()
                e.terminated_by = current_user_id
                e.termination_reason = "Bulk unenrolled by admin"
                affected += 1

        elif action == "reset_progress":
            course_id = data.get("course_id")
            for sid in student_ids:
                try:
                    if course_id:
                        enrollment = Enrollment.query.filter_by(
                            student_id=sid, course_id=course_id
                        ).first()
                        if enrollment:
                            ModuleProgress.query.filter_by(
                                student_id=sid, enrollment_id=enrollment.id
                            ).delete()
                            enrollment.progress = 0.0
                            enrollment.completed_at = None
                            affected += 1
                    else:
                        ModuleProgress.query.filter_by(student_id=sid).delete()
                        LessonCompletion.query.filter_by(student_id=sid).delete()
                        for e in Enrollment.query.filter_by(student_id=sid).all():
                            e.progress = 0.0
                            e.completed_at = None
                        affected += 1
                except Exception as ex:
                    errors.append(f"Error resetting student {sid}: {str(ex)}")

        else:
            return jsonify({
                "error": "Invalid action",
                "valid_actions": ["activate", "deactivate", "enroll", "unenroll", "reset_progress"]
            }), 400

        db.session.commit()
        return jsonify({
            "message": f"Bulk action '{action}' completed",
            "affected": affected,
            "total_requested": len(student_ids),
            "errors": errors if errors else None,
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error in bulk student action: {str(e)}", exc_info=True)
        return jsonify({"error": "Bulk action failed"}), 500


# ============================================================
# SEND MESSAGE TO STUDENT
# ============================================================
@admin_student_bp.route("/<int:student_id>/send-message", methods=["POST"])
@admin_required
def send_message_to_student(student_id):
    """Send an email/notification message to a student from admin."""
    try:
        student = User.query.get_or_404(student_id)
        data = request.get_json()

        subject = data.get("subject", "").strip()
        message = data.get("message", "").strip()

        if not subject:
            return jsonify({"error": "subject is required"}), 400
        if not message:
            return jsonify({"error": "message is required"}), 400
        if len(subject) > 200:
            return jsonify({"error": "Subject is too long (max 200 chars)"}), 400
        if len(message) > 5000:
            return jsonify({"error": "Message is too long (max 5000 chars)"}), 400

        current_user_id = get_jwt_identity()
        sender = User.query.get(current_user_id)
        sender_name = sender.full_name if sender else "Admin"

        # Build HTML email
        html_content = f"""
        <html><body style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto;">
            <div style="background: #2563eb; color: white; padding: 20px; border-radius: 8px 8px 0 0;">
                <h2 style="margin:0;">Message from Afritec Bridge LMS</h2>
            </div>
            <div style="background: #f9fafb; padding: 24px; border: 1px solid #e5e7eb; border-radius: 0 0 8px 8px;">
                <p>Dear <strong>{student.first_name or student.username}</strong>,</p>
                <div style="background: white; padding: 16px; border-left: 4px solid #2563eb; border-radius: 4px; margin: 16px 0;">
                    <p style="margin:0; white-space: pre-wrap;">{message}</p>
                </div>
                <p style="font-size: 12px; color: #6b7280; margin-top: 24px;">
                    Sent by {sender_name} · Afritec Bridge LMS
                </p>
            </div>
        </html>
        """

        try:
            from ..utils.email_utils import send_email
            email_sent = send_email(
                to=student.email,
                subject=f"[Afritec Bridge] {subject}",
                template=html_content,
                body=message
            )
        except Exception:
            email_sent = False

        # Create in-app notification regardless of email success
        try:
            from ..models.notification_models import Notification
            notif = Notification(
                user_id=student_id,
                title=subject,
                message=message,
                notification_type="admin_message",
                is_read=False,
            )
            db.session.add(notif)
            db.session.commit()
            notification_sent = True
        except Exception as ne:
            logger.warning(f"Could not create notification: {ne}")
            notification_sent = False

        logger.info(f"Admin {sender_name} sent message to student {student.username}")
        return jsonify({
            "message": "Message sent successfully",
            "email_sent": email_sent,
            "notification_sent": notification_sent,
            "recipient": student.email,
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error sending message to student {student_id}: {str(e)}")
        return jsonify({"error": "Failed to send message"}), 500


# ============================================================
# EXPORT STUDENTS CSV
# ============================================================
@admin_student_bp.route("/export", methods=["GET"])
@admin_required
def export_students():
    """Export students list as CSV with enriched data."""
    import csv
    import io
    from flask import Response

    try:
        student_role = Role.query.filter_by(name="student").first()
        if not student_role:
            return jsonify({"error": "Student role not found"}), 500

        search = request.args.get("search", "").strip()
        status_filter = request.args.get("status")
        course_filter = request.args.get("course_id", type=int)
        student_ids_param = request.args.get("student_ids")

        query = User.query.filter(User.role_id == student_role.id)

        if student_ids_param:
            ids = [int(x) for x in student_ids_param.split(",") if x.strip().isdigit()]
            if ids:
                query = query.filter(User.id.in_(ids))

        if search:
            pattern = f"%{search}%"
            query = query.filter(
                or_(User.username.ilike(pattern), User.email.ilike(pattern),
                    User.first_name.ilike(pattern), User.last_name.ilike(pattern))
            )
        if status_filter == "active":
            query = query.filter(User.is_active == True)
        elif status_filter == "inactive":
            query = query.filter(User.is_active == False)
        if course_filter:
            query = query.filter(
                User.id.in_(db.session.query(Enrollment.student_id).filter(
                    Enrollment.course_id == course_filter
                ))
            )

        students = query.order_by(User.created_at.desc()).limit(5000).all()

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "ID", "Username", "First Name", "Last Name", "Email",
            "Status", "Registered", "Last Login", "Last Activity",
            "Total Enrollments", "Active Enrollments", "Completed Enrollments",
            "Avg Progress %", "Avg Score", "Lessons Completed", "Certificates"
        ])

        for student in students:
            enrollments = Enrollment.query.filter_by(student_id=student.id).all()
            total_enroll = len(enrollments)
            active_enroll = sum(1 for e in enrollments if e.status == "active")
            completed_enroll = sum(1 for e in enrollments if e.status == "completed")
            avg_progress = round(
                sum(e.progress or 0 for e in enrollments) / total_enroll * 100, 1
            ) if total_enroll > 0 else 0
            lessons = LessonCompletion.query.filter_by(student_id=student.id, completed=True).count()
            certs = Certificate.query.filter_by(student_id=student.id).count()
            mps = ModuleProgress.query.filter_by(student_id=student.id).all()
            scores = [mp.cumulative_score or 0 for mp in mps if mp.cumulative_score is not None]
            avg_score = round(sum(scores) / len(scores), 1) if scores else 0

            writer.writerow([
                student.id, student.username,
                student.first_name or "", student.last_name or "",
                student.email,
                "Active" if student.is_active else "Inactive",
                student.created_at.strftime("%Y-%m-%d") if student.created_at else "",
                student.last_login.strftime("%Y-%m-%d %H:%M") if student.last_login else "Never",
                student.last_activity.strftime("%Y-%m-%d %H:%M") if student.last_activity else "Never",
                total_enroll, active_enroll, completed_enroll,
                avg_progress, avg_score, lessons, certs
            ])

        output.seek(0)
        filename = f"students_export_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.csv"
        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"}
        )

    except Exception as e:
        logger.error(f"Error exporting students: {str(e)}")
        return jsonify({"error": "Failed to export students"}), 500


# ============================================================
# SEND BULK MESSAGE TO STUDENTS
# ============================================================
@admin_student_bp.route("/bulk-message", methods=["POST"])
@admin_required
def bulk_message_students():
    """Send a message to multiple students at once."""
    try:
        data = request.get_json()
        student_ids = data.get("student_ids", [])
        subject = data.get("subject", "").strip()
        message = data.get("message", "").strip()

        if not student_ids:
            return jsonify({"error": "No student IDs provided"}), 400
        if not subject or not message:
            return jsonify({"error": "subject and message are required"}), 400
        if len(student_ids) > 100:
            return jsonify({"error": "Cannot message more than 100 students at once"}), 400

        current_user_id = get_jwt_identity()
        sender = User.query.get(current_user_id)
        sender_name = sender.full_name if sender else "Admin"

        sent = 0
        errors = []

        for sid in student_ids:
            student = User.query.get(sid)
            if not student:
                errors.append(f"Student {sid} not found")
                continue

            try:
                from ..models.notification_models import Notification
                notif = Notification(
                    user_id=sid,
                    title=subject,
                    message=message,
                    notification_type="admin_message",
                    is_read=False,
                )
                db.session.add(notif)
                sent += 1
            except Exception as ne:
                errors.append(f"Failed to notify student {sid}: {str(ne)}")

        db.session.commit()
        return jsonify({
            "message": f"Message sent to {sent} students",
            "sent": sent,
            "total_requested": len(student_ids),
            "errors": errors if errors else None,
        }), 200

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error in bulk message: {str(e)}")
        return jsonify({"error": "Bulk message failed"}), 500


# ============================================================
# COHORT-BASED NAVIGATION ENDPOINTS
# ============================================================

@admin_student_bp.route("/courses", methods=["GET"])
@admin_required
def list_courses_with_cohort_stats():
    """List all courses with cohort counts and enrollment stats for admin drill-down."""
    try:
        courses = Course.query.order_by(Course.title).all()
        result = []
        for course in courses:
            total = Enrollment.query.filter_by(course_id=course.id).count()
            active = Enrollment.query.filter_by(course_id=course.id, status='active').count()
            completed = Enrollment.query.filter_by(course_id=course.id, status='completed').count()
            cohort_count = ApplicationWindow.query.filter_by(course_id=course.id).count()
            result.append({
                "id": course.id,
                "title": course.title,
                "instructor_name": course.instructor.full_name if course.instructor else "Unknown",
                "enrollment_type": course.enrollment_type,
                "is_published": course.is_published,
                "total_students": total,
                "active_students": active,
                "completed_students": completed,
                "cohort_count": cohort_count,
                "thumbnail_url": getattr(course, 'thumbnail_url', None),
            })
        return jsonify({"courses": result}), 200
    except Exception as e:
        logger.error(f"Error listing courses with stats: {str(e)}")
        return jsonify({"error": "Failed to list courses"}), 500


@admin_student_bp.route("/courses/<int:course_id>/cohorts", methods=["GET"])
@admin_required
def list_cohorts_for_course(course_id):
    """List cohorts (application windows) for a course with per-cohort student counts."""
    try:
        course = Course.query.get(course_id)
        if not course:
            return jsonify({"error": "Course not found"}), 404

        cohorts = ApplicationWindow.query.filter_by(course_id=course_id) \
            .order_by(ApplicationWindow.created_at.desc()).all()

        result = []
        for cohort in cohorts:
            total = Enrollment.query.filter_by(course_id=course_id, application_window_id=cohort.id).count()
            active = Enrollment.query.filter_by(course_id=course_id, application_window_id=cohort.id, status='active').count()
            completed = Enrollment.query.filter_by(course_id=course_id, application_window_id=cohort.id, status='completed').count()
            result.append({
                "id": cohort.id,
                "cohort_label": cohort.cohort_label or f"Cohort #{cohort.id}",
                "description": cohort.description,
                "status": cohort.compute_status(),
                "opens_at": cohort.opens_at.isoformat() if cohort.opens_at else None,
                "closes_at": cohort.closes_at.isoformat() if cohort.closes_at else None,
                "cohort_start": cohort.cohort_start.isoformat() if cohort.cohort_start else None,
                "cohort_end": cohort.cohort_end.isoformat() if cohort.cohort_end else None,
                "max_students": cohort.max_students,
                "enrollment_type": cohort.get_effective_enrollment_type(),
                "total_students": total,
                "active_students": active,
                "completed_students": completed,
            })

        # Students enrolled with no cohort (direct admin enrollments)
        no_cohort_total = Enrollment.query.filter_by(course_id=course_id, application_window_id=None).count()
        if no_cohort_total > 0:
            no_cohort_active = Enrollment.query.filter_by(course_id=course_id, application_window_id=None, status='active').count()
            no_cohort_completed = Enrollment.query.filter_by(course_id=course_id, application_window_id=None, status='completed').count()
            result.append({
                "id": None,
                "cohort_label": "No Cohort",
                "description": "Students enrolled directly without a cohort",
                "status": "open",
                "opens_at": None, "closes_at": None,
                "cohort_start": None, "cohort_end": None,
                "max_students": None,
                "enrollment_type": course.enrollment_type,
                "total_students": no_cohort_total,
                "active_students": no_cohort_active,
                "completed_students": no_cohort_completed,
            })

        return jsonify({
            "course": {
                "id": course.id,
                "title": course.title,
                "instructor_name": course.instructor.full_name if course.instructor else "Unknown",
            },
            "cohorts": result,
            "total_cohorts": len(result),
        }), 200
    except Exception as e:
        logger.error(f"Error listing cohorts for course {course_id}: {str(e)}")
        return jsonify({"error": "Failed to list cohorts"}), 500


# ============================================================
# AVAILABLE COURSES FOR ENROLLMENT
# ============================================================
@admin_student_bp.route("/available-courses", methods=["GET"])
@admin_required
def get_available_courses():
    """Get list of courses available for enrollment."""
    try:
        courses = Course.query.filter_by(is_published=True).order_by(Course.title).all()
        return jsonify({
            "courses": [{
                "id": c.id,
                "title": c.title,
                "instructor": c.instructor.full_name if c.instructor else "Unknown",
                "enrollment_type": c.enrollment_type,
                "enrollments_count": Enrollment.query.filter_by(course_id=c.id, status="active").count(),
            } for c in courses]
        }), 200
    except Exception as e:
        logger.error(f"Error getting available courses: {str(e)}")
        return jsonify({"error": "Failed to get courses"}), 500


# ============================================================
# CERTIFICATE MANAGEMENT - ADMIN VALIDATION
# ============================================================

@admin_student_bp.route("/<int:student_id>/certificates/all-eligibility", methods=["GET"])
@admin_required
def get_student_all_certificates_eligibility(student_id):
    """Get certificate eligibility for ALL enrolled courses of a student"""
    try:
        student = User.query.get(student_id)
        if not student:
            return jsonify({"error": "Student not found"}), 404
        
        # Get all enrollments for this student
        enrollments = Enrollment.query.filter_by(student_id=student_id).all()
        
        certificates_data = []
        for enrollment in enrollments:
            try:
                course = Course.query.get(enrollment.course_id)
                if not course:
                    continue
                
                eligible, reason, requirements_raw = CertificateService.check_certificate_eligibility(
                    student_id, course.id
                )
                
                # Canonical eligibility payload is flat (no nested details).
                if isinstance(requirements_raw, dict) and 'eligible' in requirements_raw:
                    requirements = {
                        "completed_modules": requirements_raw.get("completed_modules", 0),
                        "total_modules": requirements_raw.get("total_modules", 0),
                        "failed_modules": requirements_raw.get("failed_modules", 0),
                        "overall_score": requirements_raw.get("overall_score", 0),
                        "passing_score": requirements_raw.get("required_score", 70),
                        "module_details": [
                            {
                                "module_id": mod.get("module_id"),
                                "module": mod.get("module_name", "Unknown"),
                                "status": mod.get("status", "unknown"),
                                "score": mod.get("score", 0),
                                "attempts": mod.get("attempts", 0),
                                "is_passing": mod.get("is_passing", False),
                            }
                            for mod in requirements_raw.get("module_breakdown", [])
                        ],
                        "portfolio_items": 0,
                        "failure_reasons": requirements_raw.get("failure_reasons", []),
                        "summary": requirements_raw.get("summary", reason),
                        "next_steps": requirements_raw.get("next_steps", []),
                        "error_code": requirements_raw.get("error_code"),
                    }
                elif isinstance(requirements_raw, dict):
                    # Legacy fallback shape
                    details = requirements_raw.get("details", {})
                    module_breakdown = details.get("module_breakdown", [])
                    module_details = []
                    for mod in module_breakdown:
                        module_details.append({
                            "module_id": mod.get("module_id"),
                            "module": mod.get("module_name", "Unknown"),
                            "status": mod.get("status", "unknown"),
                            "score": mod.get("score", 0),
                            "attempts": mod.get("attempts", 0),
                        })
                    overall_score = requirements_raw.get("overall_score", 0)
                    if overall_score == 0 and hasattr(enrollment, 'course_score') and enrollment.course_score:
                        overall_score = float(enrollment.course_score)
                    failed_raw = details.get("failed_modules", {})
                    requirements = {
                        "completed_modules": requirements_raw.get("completed_modules", 0),
                        "total_modules": requirements_raw.get("total_modules", 0),
                        "failed_modules": failed_raw.get("count", 0) if isinstance(failed_raw, dict) else 0,
                        "overall_score": overall_score,
                        "passing_score": requirements_raw.get("required_score", 70),
                        "module_details": module_details,
                        "portfolio_items": 0,
                        "failure_reasons": requirements_raw.get("failure_reasons", []),
                        "summary_details": details,
                    }
                else:
                    requirements = {}
                
                # Check if certificate already exists
                existing_cert = Certificate.query.filter_by(
                    student_id=student_id,
                    course_id=course.id,
                    enrollment_id=enrollment.id
                ).first()
                
                certificates_data.append({
                    "course_id": course.id,
                    "course_title": course.title,
                    "enrollment_id": enrollment.id,
                    "enrollment_status": enrollment.status,
                    "enrollment_progress": float(enrollment.progress) if enrollment.progress else 0.0,
                    "enrollment_course_score": float(enrollment.course_score) if hasattr(enrollment, 'course_score') and enrollment.course_score else 0.0,
                    "eligible": eligible,
                    "reason": str(reason),
                    "requirements": requirements,
                    "certificate_exists": existing_cert is not None,
                    "certificate_id": existing_cert.id if existing_cert else None,
                    "certificate_issued_at": existing_cert.issued_at.isoformat() if existing_cert and existing_cert.issued_at else None,
                })
            except Exception as inner_e:
                logger.warning(f"Error checking eligibility for course {enrollment.course_id} for student {student_id}: {str(inner_e)}", exc_info=True)
                # Still include the enrollment but with error status
                # Try to get the enrollment's actual course_score
                fallback_score = 0.0
                if hasattr(enrollment, 'course_score') and enrollment.course_score:
                    fallback_score = float(enrollment.course_score)
                
                certificates_data.append({
                    "course_id": enrollment.course_id,
                    "course_title": "Unknown Course",
                    "enrollment_id": enrollment.id,
                    "enrollment_status": enrollment.status,
                    "enrollment_progress": float(enrollment.progress) if enrollment.progress else 0.0,
                    "enrollment_course_score": fallback_score,
                    "eligible": False,
                    "reason": "Error checking eligibility",
                    "requirements": {
                        "error": str(inner_e),
                        "module_details": [],
                        "overall_score": fallback_score,
                    },
                    "certificate_exists": False,
                    "certificate_id": None,
                    "certificate_issued_at": None,
                })
        
        return jsonify({
            "success": True,
            "student_id": student_id,
            "student_name": student.full_name or student.username,
            "total_enrollments": len(enrollments),
            "certificates": certificates_data
        }), 200
    
    except Exception as e:
        logger.error(f"Error getting certificate eligibility for student {student_id}: {str(e)}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"Failed to get certificate eligibility: {str(e)}"
        }), 500


@admin_student_bp.route("/<int:student_id>/certificates/validate/<int:course_id>", methods=["POST"])
@admin_required
def validate_certificate_admin(student_id, course_id):
    """
    Admin endpoint to manually validate and award certificate to a student.
    This bypasses normal eligibility checks.
    """
    try:
        student = User.query.get(student_id)
        if not student:
            return jsonify({"error": "Student not found"}), 404
        
        course = Course.query.get(course_id)
        if not course:
            return jsonify({"error": "Course not found"}), 404
        
        # Get enrollment
        enrollment = Enrollment.query.filter_by(
            student_id=student_id, course_id=course_id
        ).first()
        
        if not enrollment:
            return jsonify({"error": "Student not enrolled in this course"}), 400
        
        # Get request data
        data = request.get_json() or {}
        admin_reason = data.get("reason", "Manually validated by admin")
        override_incomplete = data.get("force_override", False)
        
        # If force_override, mark enrollment as completed first
        if override_incomplete and enrollment.status != 'completed':
            enrollment.status = 'completed'
            enrollment.completed_at = now_local()
            enrollment.progress = 1.0
            db.session.flush()
        
        # Now generate certificate (should be eligible after status update)
        success, message, certificate_data = CertificateService.generate_certificate(
            student_id, course_id, force=override_incomplete
        )
        
        if success:
            return jsonify({
                "success": True,
                "message": f"Certificate validated and awarded: {message}",
                "admin_action": {
                    "validated_by_admin": True,
                    "reason": admin_reason,
                    "validated_at": datetime.utcnow().isoformat(),
                    "override_used": override_incomplete
                },
                "certificate": certificate_data
            }), 200
        else:
            return jsonify({
                "success": False,
                "error": f"Could not generate certificate: {message}"
            }), 400
    
    except Exception as e:
        db.session.rollback()
        logger.error(f"Error validating certificate for student {student_id}: {str(e)}")
        return jsonify({
            "success": False,
            "error": "Failed to validate certificate"
        }), 500


# ============================================================
# MODULE GRADING - MANUAL GRADING OF NON-COMPLETED MODULES
# ============================================================

@admin_student_bp.route("/<int:student_id>/modules/<int:module_id>/grade", methods=["POST"])
@admin_required
def grade_module_manual(student_id, module_id):
    """
    Manually grade a non-completed module for a student.
    Score is applied to all quizzes, assignments, and projects in the module.
    """
    try:
        student = User.query.get(student_id)
        if not student:
            return jsonify({"error": "Student not found"}), 404
        
        module = Module.query.get(module_id)
        if not module:
            return jsonify({"error": "Module not found"}), 404
        
        # Get request data
        data = request.get_json() or {}
        score = data.get("score")
        reason = data.get("reason", "Manually graded by admin")
        
        # Validate score
        if score is None or not isinstance(score, (int, float)):
            return jsonify({"error": "Score must be a number between 0 and 100"}), 400
        
        score = float(score)
        if score < 0 or score > 100:
            return jsonify({"error": "Score must be between 0 and 100"}), 400
        
        # Get all quizzes in this module — module-level finals AND lesson-linked
        lesson_ids = [lesson.id for lesson in Lesson.query.filter_by(module_id=module_id).all()]
        quizzes = Quiz.query.filter(
            or_(
                Quiz.module_id == module_id,
                Quiz.lesson_id.in_(lesson_ids) if lesson_ids else False
            )
        ).all()
        updated_count = 0
        
        # Update all quiz submissions for this student
        for quiz in quizzes:
            submissions = Submission.query.filter_by(
                student_id=student_id,
                quiz_id=quiz.id
            ).all()
            
            for submission in submissions:
                submission.score = score
                submission.graded_at = now_local()
                submission.graded_by = get_jwt_identity()  # Admin user ID
                db.session.add(submission)
                updated_count += 1
        
        # Get all assignments in this module — module-linked AND lesson-linked
        assignments = Assignment.query.filter(
            or_(
                Assignment.module_id == module_id,
                Assignment.lesson_id.in_(lesson_ids) if lesson_ids else False
            )
        ).all()
        
        # Update all assignment submissions for this student
        for assignment in assignments:
            submissions = AssignmentSubmission.query.filter_by(
                student_id=student_id,
                assignment_id=assignment.id
            ).all()
            
            for submission in submissions:
                submission.grade = score
                submission.graded_at = now_local()
                submission.graded_by = get_jwt_identity()  # Admin user ID
                db.session.add(submission)
                updated_count += 1
        
        # Get all projects in this module (projects can span multiple modules via JSON module_ids)
        course = module.course
        all_projects = Project.query.filter_by(course_id=course.id).all()
        
        # Update all project submissions for this student that include this module
        for project in all_projects:
            # Check if this project includes the current module
            project_modules = project.get_modules()  # Returns list of module IDs
            if module_id not in project_modules:
                continue  # Skip projects that don't include this module
            
            submissions = ProjectSubmission.query.filter_by(
                student_id=student_id,
                project_id=project.id
            ).all()
            
            for submission in submissions:
                submission.grade = score
                submission.graded_at = now_local()
                submission.graded_by = get_jwt_identity()  # Admin user ID
                db.session.add(submission)
                updated_count += 1
        
        # Get or create ModuleProgress
        # Find the enrollment for this student in the course containing this module
        course = module.course
        enrollment = Enrollment.query.filter_by(
            student_id=student_id,
            course_id=course.id
        ).first()
        
        if not enrollment:
            return jsonify({"error": "Student not enrolled in this course"}), 400
        
        module_progress = ModuleProgress.query.filter_by(
            student_id=student_id,
            module_id=module_id,
            enrollment_id=enrollment.id
        ).first()
        
        if not module_progress:
            module_progress = ModuleProgress(
                student_id=student_id,
                module_id=module_id,
                enrollment_id=enrollment.id
            )
            db.session.add(module_progress)
        
        # Update module progress with the manual grade. Every component is set
        # to the override so a later recalculation cannot silently dilute it;
        # the is_manually_graded flag makes the stored values authoritative.
        module_progress.cumulative_score = score
        module_progress.course_contribution_score = score
        module_progress.quiz_score = score
        module_progress.assignment_score = score
        module_progress.project_score = score
        module_progress.final_assessment_score = score
        module_progress.status = 'completed'
        module_progress.completed_at = now_local()
        module_progress.started_at = module_progress.started_at or now_local()
        module_progress.unlocked_at = module_progress.unlocked_at or now_local()
        module_progress.prerequisites_met = True
        module_progress.is_manually_graded = True
        db.session.add(module_progress)

        # A graded module should open the next one and refresh course progress,
        # exactly like the automatic completion path.
        from ..services.progression_service import ProgressionService
        ProgressionService._unlock_next_module(student_id, module_id, enrollment.id)
        from ..services.enrollment_progress_service import EnrollmentProgressService
        EnrollmentProgressService.sync_enrollment(enrollment, commit=False)

        # Commit all changes
        db.session.commit()
        
        # Prepare response with details
        return jsonify({
            "success": True,
            "message": f"Module '{module.title}' manually graded successfully",
            "admin_action": {
                "graded_by_admin": True,
                "reason": reason,
                "graded_at": datetime.utcnow().isoformat(),
                "score": score,
                "assessments_updated": updated_count
            },
            "module_progress": {
                "module_id": module_id,
                "module_title": module.title,
                "score": score,
                "status": "completed",
                "is_manually_graded": True,
                "completed_at": datetime.utcnow().isoformat()
            }
        }), 200
    
    except Exception as e:
        db.session.rollback()
        logger.error(f"Error grading module {module_id} for student {student_id}: {str(e)}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"Failed to grade module: {str(e)}"
        }), 500


@admin_student_bp.route("/<int:student_id>/modules/<int:module_id>/assessments", methods=["GET"])
@admin_required
def get_module_assessments(student_id, module_id):
    """
    Get all assessments (quizzes, assignments, projects) in a module for a student.
    Shows what will be graded when manually grading a module.
    """
    try:
        student = User.query.get(student_id)
        if not student:
            return jsonify({"error": "Student not found"}), 404
        
        module = Module.query.get(module_id)
        if not module:
            return jsonify({"error": "Module not found"}), 404
        
        # Get quizzes in module
        quizzes = Quiz.query.filter_by(module_id=module_id).all()
        quiz_data = []
        for quiz in quizzes:
            submission = Submission.query.filter_by(
                student_id=student_id,
                quiz_id=quiz.id
            ).first()
            quiz_data.append({
                "id": quiz.id,
                "title": quiz.title,
                "type": "quiz",
                "current_score": submission.score if submission else None,
                "submission_exists": submission is not None,
                "submission_date": submission.submission_date.isoformat() if submission and submission.submission_date else None
            })
        
        # Get assignments in module
        assignments = Assignment.query.filter_by(module_id=module_id).all()
        assignment_data = []
        for assignment in assignments:
            submission = AssignmentSubmission.query.filter_by(
                student_id=student_id,
                assignment_id=assignment.id
            ).first()
            assignment_data.append({
                "id": assignment.id,
                "title": assignment.title,
                "type": "assignment",
                "current_score": submission.grade if submission else None,
                "submission_exists": submission is not None,
                "submission_date": submission.submitted_at.isoformat() if submission and submission.submitted_at else None
            })
        
        # Get projects in module (projects can span multiple modules via JSON module_ids)
        course = module.course
        all_projects = Project.query.filter_by(course_id=course.id).all()
        project_data = []
        
        for project in all_projects:
            # Check if this project includes the current module
            project_modules = project.get_modules()  # Returns list of module IDs
            if module_id not in project_modules:
                continue  # Skip projects that don't include this module
            
            submission = ProjectSubmission.query.filter_by(
                student_id=student_id,
                project_id=project.id
            ).first()
            project_data.append({
                "id": project.id,
                "title": project.title,
                "type": "project",
                "current_score": submission.grade if submission else None,
                "submission_exists": submission is not None,
                "submission_date": submission.submitted_at.isoformat() if submission and submission.submitted_at else None
            })
        
        return jsonify({
            "success": True,
            "module_id": module_id,
            "module_title": module.title,
            "assessments": {
                "quizzes": quiz_data,
                "assignments": assignment_data,
                "projects": project_data
            },
            "total_assessments": len(quiz_data) + len(assignment_data) + len(project_data)
        }), 200
    
    except Exception as e:
        logger.error(f"Error getting assessments for module {module_id}: {str(e)}", exc_info=True)
        return jsonify({
            "success": False,
            "error": f"Failed to get module assessments: {str(e)}"
        }), 500
