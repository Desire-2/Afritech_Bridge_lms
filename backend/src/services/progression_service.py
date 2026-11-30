from ..utils.time_utils import now_local
# Progression Service - Handle strict course progression logic
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from flask import current_app
from sqlalchemy.exc import IntegrityError

from ..models.user_models import db, User
from ..models.course_models import Course, Module, Lesson, Enrollment, Quiz
from ..models.student_models import (
    ModuleProgress, LessonCompletion, AssessmentAttempt, StudentTranscript, StudentSuspension
)
from ..models.quiz_progress_models import QuizAttempt


class ProgressionService:
    """Service class for handling strict course progression logic"""
    
    @staticmethod
    def get_student_course_progress(student_id: int, course_id: int) -> Dict:
        """
        Get comprehensive progress information for a student in a course
        
        Args:
            student_id: ID of the student
            course_id: ID of the course
            
        Returns:
            Dictionary containing detailed progress information
        """
        try:
            enrollment = Enrollment.query.filter_by(
                student_id=student_id, course_id=course_id
            ).first()
            
            if not enrollment:
                return {"error": "Enrollment not found"}
            
            course = Course.query.get(course_id)
            # Use cohort-aware module release logic
            cohort_id = enrollment.application_window_id if enrollment else None
            # Released modules are what the learner may work on RIGHT NOW.
            modules = course.get_released_modules(cohort_id=cohort_id)

            # Progress/completion is measured against the whole published
            # course - releasing content gradually must never make an
            # unfinished course look 100% complete.
            from ..services.enrollment_progress_service import EnrollmentProgressService
            counts = EnrollmentProgressService.get_progress_counts(
                student_id, course_id, enrollment
            )

            progress_data = {
                "course": course.to_dict(),
                "enrollment": enrollment.to_dict(),
                "modules": [],
                "overall_progress": counts["progress"] * 100,
                "total_modules": counts["total_modules"],
                "completed_modules": counts["completed_modules"],
                "released_module_count": counts["released_modules"],
                "is_course_complete": counts["is_complete"],
                "current_module": None,
                "can_proceed": False,
                "locked_modules": 0,
                "suspension_status": ProgressionService.check_student_suspension_status(student_id, course_id)
            }
            
            completed_modules = 0
            current_module_found = False
            
            for module in modules:
                module_progress = ModuleProgress.query.filter_by(
                    student_id=student_id,
                    module_id=module.id,
                    enrollment_id=enrollment.id
                ).first()
                
                if not module_progress:
                    # Initialize if missing
                    module_progress = ProgressionService._initialize_module_progress(
                        student_id, module.id, enrollment.id
                    )
                
                module_data = {
                    "module": module.to_dict(include_lessons=True),
                    "progress": module_progress.to_dict(),
                    "lessons_completed": [],
                    "assessments": []
                }
                
                # Get lesson completion status
                lessons = module.lessons.order_by('order').all()
                for lesson in lessons:
                    completion = LessonCompletion.query.filter_by(
                        student_id=student_id, lesson_id=lesson.id
                    ).first()
                    
                    lesson_data = lesson.to_dict()
                    lesson_data['completed'] = bool(completion and completion.completed)
                    lesson_data['completed_at'] = completion.completed_at.isoformat() if completion and completion.completed else None
                    lesson_data['time_spent'] = completion.time_spent if completion else 0
                    
                    module_data["lessons_completed"].append(lesson_data)
                
                # Get assessment attempts
                attempts = AssessmentAttempt.query.filter_by(
                    student_id=student_id, module_id=module.id
                ).all()
                
                module_data["assessments"] = [attempt.to_dict() for attempt in attempts]
                
                # Track progress
                if module_progress.status == 'completed':
                    completed_modules += 1
                elif module_progress.status in ['unlocked', 'in_progress'] and not current_module_found:
                    progress_data["current_module"] = module_data
                    current_module_found = True
                
                if module_progress.status == 'locked':
                    progress_data["locked_modules"] += 1
                
                progress_data["modules"].append(module_data)
            
            # NOTE: overall_progress was previously derived from the released
            # modules only, so finishing the currently released modules made a
            # course look 100% complete. It now comes from the published-course
            # counts computed above.
            
            # Check if can proceed (unlock next modules)
            progress_data["can_proceed"] = ProgressionService._can_unlock_next_module(
                student_id, course_id, enrollment.id
            )
            
            return progress_data
            
        except Exception as e:
            current_app.logger.error(f"Progress retrieval error: {str(e)}")
            return {"error": "Failed to retrieve progress"}
    
    @staticmethod
    def check_lesson_quiz_requirement(lesson_id: int) -> Tuple[bool, Optional[Dict]]:
        """
        Check if a lesson has a quiz assigned to it
        
        Args:
            lesson_id: ID of the lesson
            
        Returns:
            Tuple of (has_quiz, quiz_data)
        """
        try:
            quiz = Quiz.query.filter_by(lesson_id=lesson_id, is_published=True).first()
            
            if quiz:
                return True, {
                    "quiz_id": quiz.id,
                    "quiz_title": quiz.title,
                    "passing_score": quiz.passing_score
                }
            return False, None
            
        except Exception as e:
            current_app.logger.error(f"Quiz check error: {str(e)}")
            return False, None
    
    @staticmethod
    def has_passed_quiz(student_id: int, quiz_id: int) -> Tuple[bool, Optional[float]]:
        """
        Check if student has passed the quiz
        
        Args:
            student_id: ID of the student
            quiz_id: ID of the quiz
            
        Returns:
            Tuple of (passed, score)
        """
        try:
            quiz = Quiz.query.get(quiz_id)
            if not quiz:
                return False, None
            
            # Get best attempt. QuizAttempt.user_id is the mapped column
            # (there is no student_id on the model).
            attempts = QuizAttempt.query.filter_by(
                user_id=student_id,
                quiz_id=quiz_id
            ).order_by(QuizAttempt.created_at.desc()).all()
            
            if not attempts:
                return False, None
            
            best_attempt = max(attempts, key=lambda a: a.score_percentage if a.score_percentage else 0)
            score = best_attempt.score_percentage or 0
            passing_score = quiz.passing_score or 70
            
            return score >= passing_score, score
            
        except Exception as e:
            current_app.logger.exception(f"Quiz pass check error for quiz {quiz_id}: {str(e)}")
            raise
    
    @staticmethod
    def complete_lesson(student_id: int, lesson_id: int, time_spent: int = 0) -> Tuple[bool, str, Dict]:
        """
        Mark a lesson as completed with strict progression checking and quiz requirements
        
        Args:
            student_id: ID of the student
            lesson_id: ID of the lesson to complete
            time_spent: Time spent on lesson in seconds
            
        Returns:
            Tuple of (success, message, progress_data)
        """
        try:
            lesson = Lesson.query.get(lesson_id)
            if not lesson:
                return False, "Lesson not found", {}
            
            module = lesson.module
            course = module.course
            
            # Check if student is enrolled
            enrollment = Enrollment.query.filter_by(
                student_id=student_id, course_id=course.id
            ).first()
            
            if not enrollment:
                return False, "Not enrolled in this course", {}
            
            # Check if module is unlocked
            module_progress = ModuleProgress.query.filter_by(
                student_id=student_id,
                module_id=module.id,
                enrollment_id=enrollment.id
            ).first()
            
            if not module_progress or module_progress.status == 'locked':
                return False, "Module is locked. Complete previous modules first", {}
            
            # Check if previous lessons in module are completed (strict progression)
            # The column is optional/legacy - never crash when it is absent.
            if getattr(course, 'strict_progression', False):
                previous_lessons = module.lessons.filter(
                    Lesson.order < lesson.order
                ).all()
                
                for prev_lesson in previous_lessons:
                    completion = LessonCompletion.query.filter_by(
                        student_id=student_id, lesson_id=prev_lesson.id
                    ).first()
                    
                    if not completion:
                        return False, f"Complete lesson '{prev_lesson.title}' first", {}
            
            # Check if already completed — upgrade autosave rows rather than
            # returning early: an existing LessonCompletion with completed=False
            # is a progress snapshot, not a completion record.
            existing_completion = LessonCompletion.query.filter_by(
                student_id=student_id, lesson_id=lesson_id
            ).first()
            
            if existing_completion and existing_completion.completed:
                return True, "Lesson already completed", existing_completion.to_dict()

            # Video gate: this legacy completion path used to skip the watch
            # requirement entirely, so a caller could mark an unwatched video
            # lesson complete (bypassing the canonical student route). Mirror
            # the authoritative requirement before doing anything else.
            from ..services.lesson_completion_service import LessonCompletionService
            from ..routes.student_routes import _mixed_video_section_indices
            has_video_content = lesson.content_type == 'video' or bool(
                _mixed_video_section_indices(lesson.content_data)
            )
            if has_video_content and (
                existing_completion is None
                or not LessonCompletionService._check_video_requirements(
                    lesson, existing_completion
                )
            ):
                return False, "Watch at least 90% of the lesson video content before completing", {
                    "requirements": {"video_requirements_met": False}
                }
            
            # ✅ NEW: Check if lesson has a quiz requirement
            has_quiz, quiz_info = ProgressionService.check_lesson_quiz_requirement(lesson_id)
            
            if has_quiz and quiz_info:
                # Quiz is assigned to this lesson - check if student has passed it
                has_passed, quiz_score = ProgressionService.has_passed_quiz(student_id, quiz_info["quiz_id"])
                
                if not has_passed:
                    # Return a special response indicating quiz is required
                    return False, "Quiz required", {
                        "quiz_required": True,
                        "quiz_id": quiz_info["quiz_id"],
                        "quiz_title": quiz_info["quiz_title"],
                        "passing_score": quiz_info["passing_score"],
                        "current_score": quiz_score,
                        "message": f"Complete and pass the quiz '{quiz_info['quiz_title']}' (minimum {quiz_info['passing_score']}%) to complete this lesson"
                    }
            
            # Create or upgrade the completion record
            if existing_completion:
                existing_completion.completed = True
                existing_completion.completed_at = now_local()
                existing_completion.time_spent = time_spent
                existing_completion.reading_progress = max(
                    existing_completion.reading_progress or 0.0, 100.0
                )
                existing_completion.engagement_score = max(
                    existing_completion.engagement_score or 0.0, 100.0
                )
                existing_completion.updated_at = now_local()
                completion = existing_completion
            else:
                completion = LessonCompletion(
                    student_id=student_id,
                    lesson_id=lesson_id,
                    time_spent=time_spent,
                    completed=True,  # Mark as completed
                    completed_at=now_local(),
                    reading_progress=100.0,  # Default to 100% if completing manually
                    engagement_score=100.0  # Default to 100% for completed lessons
                )
                db.session.add(completion)
            
            current_app.logger.info(f"📚 Lesson completion prepared: lesson_id={lesson_id}, student_id={student_id}")
            
            # Update module progress if needed
            if module_progress.status == 'unlocked':
                module_progress.status = 'in_progress'
                module_progress.started_at = now_local()
            
            # Update course contribution score (10% of total) - now uses lesson scores
            ProgressionService._update_course_contribution_score(
                student_id, module.id, enrollment.id
            )
            
            # Commit and ensure data is fresh
            db.session.commit()
            db.session.refresh(completion)
            
            current_app.logger.info(f"✅ Lesson {lesson_id} completion committed to database")
            
            return True, "Lesson completed successfully", completion.to_dict()
            
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Lesson completion error: {str(e)}")
            return False, "Failed to complete lesson", {}
    
    @staticmethod
    def check_module_completion(student_id: int, module_id: int, enrollment_id: int) -> Tuple[bool, str]:
        """
        Check if module can be marked as completed based on STRICT lesson-level requirements.
        
        Enhanced with strict validation:
        1. ALL lessons in module must satisfy individual requirements
        2. Module cumulative score >= 70% (reduced from 80% for improved accessibility)
        3. No lesson can have unsatisfied quiz/assignment requirements
        
        Args:
            student_id: ID of the student
            module_id: ID of the module
            enrollment_id: ID of the enrollment
            
        Returns:
            Tuple of (can_complete, detailed_reason)
        """
        try:
            module_progress = ModuleProgress.query.filter_by(
                student_id=student_id,
                module_id=module_id,
                enrollment_id=enrollment_id
            ).first()
            
            if not module_progress:
                current_app.logger.warning(f"Module progress not found for student={student_id}, module={module_id}")
                return False, "Module progress not found"
            
            # Get module and lessons
            module = Module.query.get(module_id)
            if not module:
                return False, "Module not found"

            # A project can span several modules, but it only gates the LAST
            # one it covers. That gate is authoritative: even a student who
            # reaches the passing score through other components must finish
            # the project before this module can be completed.
            from .project_scoring_service import project_gate_blocker
            gate_blocker = project_gate_blocker(student_id, module_id, module.course_id)
            if gate_blocker:
                current_app.logger.info(
                    f"Module {module_id} BLOCKED by project gate: {gate_blocker}"
                )
                return False, gate_blocker

            # Published lessons only — drafts must not block completion
            lessons = [
                lesson for lesson in module.lessons.order_by(Lesson.order).all()
                if getattr(lesson, 'is_published', True)
            ]
            if not lessons:
                # No published lessons: fall back to score-only evaluation
                # (empty-module policy: assessments alone can satisfy a module)
                lessons = []
            
            # STRICT LESSON VALIDATION: Check EVERY lesson individually
            from ..services.lesson_completion_service import LessonCompletionService
            
            lesson_failures = []
            lessons_checked = 0
            
            for lesson in lessons:
                lessons_checked += 1
                completion = LessonCompletion.query.filter_by(
                    student_id=student_id,
                    lesson_id=lesson.id
                ).first()
                
                if not completion:
                    lesson_failures.append(f"Lesson '{lesson.title}' not started")
                    continue
                
                # Check comprehensive lesson requirements
                can_complete_lesson, req_reason, req_data = LessonCompletionService.check_lesson_completion_requirements(
                    student_id, lesson.id
                )
                
                if not can_complete_lesson:
                    missing_reqs = req_data.get("missing_requirements", []) if isinstance(req_data, dict) else []
                    if not missing_reqs and req_reason:
                        missing_reqs = [req_reason]
                    lesson_failures.append(f"Lesson '{lesson.title}': {', '.join(missing_reqs) if missing_reqs else req_reason}")
                    continue
                
                # Check lesson score threshold (LESSON_PASSING_SCORE minimum)
                from ..config.scoring import LESSON_PASSING_SCORE, MODULE_PASSING_SCORE
                lesson_score = completion.calculate_lesson_score()
                if lesson_score < LESSON_PASSING_SCORE:
                    lesson_failures.append(f"Lesson '{lesson.title}' score {lesson_score:.1f}% < {LESSON_PASSING_SCORE:.0f}%")
            
            # If ANY lesson fails, module cannot be completed
            if lesson_failures:
                failure_summary = f"Module BLOCKED - {len(lesson_failures)} lesson requirement(s) not satisfied: {'; '.join(lesson_failures[:3])}"
                if len(lesson_failures) > 3:
                    failure_summary += f" (and {len(lesson_failures) - 3} more)"
                
                current_app.logger.info(f"Module {module_id} BLOCKED due to lesson failures: {lesson_failures}")
                return False, failure_summary
            
            # All lessons passed - now check module-level score
            cumulative_score = module_progress.calculate_cumulative_score()
            current_app.logger.info(f"All lessons passed. Module {module_id} cumulative_score={cumulative_score:.2f}% for student {student_id}")
            
            # Check if meets the module passing requirement
            from ..config.scoring import MODULE_PASSING_SCORE
            if cumulative_score >= MODULE_PASSING_SCORE:
                current_app.logger.info(f"Module {module_id} PASSED with {cumulative_score:.2f}% - all {lessons_checked} lessons satisfied - unlocking next module")
                
                # Mark module as completed and save cumulative score
                module_progress.status = 'completed'
                module_progress.completed_at = now_local()
                module_progress.cumulative_score = cumulative_score
                
                current_app.logger.info(f"🎯 Setting module {module_id} status='completed', completed_at={module_progress.completed_at}, cumulative_score={cumulative_score}")
                
                # Unlock next module
                ProgressionService._unlock_next_module(student_id, module_id, enrollment_id)
                
                # Keep derived enrollment completion in step NOW (write path
                # owns enrollment status — GET endpoints never write it).
                from .enrollment_progress_service import EnrollmentProgressService
                if enrollment_id:
                    enrollment = Enrollment.query.get(enrollment_id)
                    if enrollment:
                        EnrollmentProgressService.sync_enrollment(enrollment, commit=False)
                
                db.session.commit()
                current_app.logger.info(f"✅ Module {module_id} completion committed to database")
                
                return True, f"Module completed successfully! Score: {cumulative_score:.1f}%, All {lessons_checked} lessons satisfied requirements"
                
            else:
                # Module score insufficient even though lessons passed
                current_app.logger.info(f"Module {module_id} lessons passed but score {cumulative_score:.2f}% < 70%")
                
                # M-9: never downgrade a completed module on recomputation
                if module_progress.status == 'completed':
                    return False, (
                        f"Module already completed with {module_progress.cumulative_score or 0:.1f}%; "
                        f"current recomputation {cumulative_score:.1f}% does not reopen it"
                    )
                
                # Check if this is a final attempt that fails
                if module_progress.attempts_count >= module_progress.max_attempts:
                    # Suspend student from course
                    success, suspension_msg = ProgressionService._suspend_student_from_course(
                        student_id, module_id, enrollment_id, module_progress.attempts_count
                    )
                    if success:
                        return False, f"All lessons satisfied but insufficient module score: {cumulative_score:.1f}%. {suspension_msg}"
                    else:
                        return False, f"All lessons satisfied but insufficient module score: {cumulative_score:.1f}% and suspension failed: {suspension_msg}"
                else:
                    # Mark as failed but allow retake — only write once to avoid
                    # rewriting failed_at on every frontend poll (M-5)
                    if module_progress.status != 'failed':
                        module_progress.status = 'failed'
                        module_progress.failed_at = now_local()
                        db.session.commit()
                    remaining_attempts = module_progress.max_attempts - module_progress.attempts_count
                    return False, f"All lessons satisfied but module score {cumulative_score:.1f}% < 70% required. {remaining_attempts} attempts remaining."
                
        except Exception as e:
            current_app.logger.error(f"Module completion check error: {str(e)}")
            return False, f"Error checking module completion: {str(e)}"
    
    @staticmethod
    def attempt_module_retake(student_id: int, module_id: int, enrollment_id: int) -> Tuple[bool, str]:
        """
        Allow student to retake a failed module (up to 3 attempts)
        
        Args:
            student_id: ID of the student
            module_id: ID of the module to retake
            enrollment_id: ID of the enrollment
            
        Returns:
            Tuple of (success, message)
        """
        try:
            module_progress = ModuleProgress.query.filter_by(
                student_id=student_id,
                module_id=module_id,
                enrollment_id=enrollment_id
            ).first()
            
            if not module_progress:
                return False, "Module progress not found"
            
            if module_progress.status != 'failed':
                return False, "Module is not in failed status"
            
            if module_progress.attempts_count >= module_progress.max_attempts:
                return False, "Maximum attempts reached. Course access revoked"
            
            from ..models.quiz_progress_models import QuizAttempt
            from ..models.course_models import (
                Quiz, Assignment, AssignmentSubmission, Project, ProjectSubmission
            )
            from sqlalchemy import or_
            
            module = Module.query.get(module_id)
            lesson_ids = [lesson.id for lesson in module.lessons] if module else []
            
            # Reset module progress for retake
            module_progress.attempts_count += 1
            module_progress.status = 'unlocked'
            module_progress.started_at = None
            module_progress.failed_at = None
            module_progress.completed_at = None
            
            # Reset scores
            module_progress.course_contribution_score = 0.0
            module_progress.quiz_score = 0.0
            module_progress.assignment_score = 0.0
            module_progress.project_score = 0.0
            module_progress.final_assessment_score = 0.0
            module_progress.cumulative_score = 0.0
            
            # Clear lesson completions for retake
            LessonCompletion.query.filter_by(student_id=student_id).filter(
                LessonCompletion.lesson.has(module_id=module_id)
            ).delete(synchronize_session='fetch')
            
            # Clear assessment attempts for retake
            AssessmentAttempt.query.filter_by(
                student_id=student_id, module_id=module_id
            ).delete(synchronize_session='fetch')
            
            # Invalidate quiz attempts (lesson quizzes + module-level final)
            # so score synchronization cannot resurrect pre-retake grades
            if lesson_ids or module:
                quiz_ids = [
                    q.id for q in Quiz.query.filter(
                        or_(
                            Quiz.lesson_id.in_(lesson_ids) if lesson_ids else False,
                            Quiz.module_id == module_id
                        )
                    ).all()
                ] if (lesson_ids or module) else []
                if quiz_ids:
                    QuizAttempt.query.filter(
                        QuizAttempt.user_id == student_id,
                        QuizAttempt.quiz_id.in_(quiz_ids)
                    ).delete(synchronize_session='fetch')
            
            # Invalidate assignment submissions attached to this module —
            # lesson-linked AND module-linked assignments both count
            assignment_conditions = [Assignment.module_id == module_id]
            if lesson_ids:
                assignment_conditions.append(Assignment.lesson_id.in_(lesson_ids))
            assignment_ids = [
                a.id for a in Assignment.query.filter(
                    or_(*assignment_conditions)
                ).all()
            ]
            if assignment_ids:
                AssignmentSubmission.query.filter(
                    AssignmentSubmission.student_id == student_id,
                    AssignmentSubmission.assignment_id.in_(assignment_ids)
                ).delete(synchronize_session='fetch')
            
            # Invalidate submissions only for projects this module is held to
            # — the last module each is assigned to. Retaking an earlier module
            # that a shared project spans must not wipe the work a later module
            # still counts.
            if module:
                ordered_modules = Module.query.filter_by(
                    course_id=module.course_id
                ).order_by(Module.order, Module.id).all()
                for project in Project.query.filter_by(
                    course_id=module.course_id
                ).all():
                    if not project.gates_module(module_id, ordered_modules):
                        continue
                    ProjectSubmission.query.filter(
                        ProjectSubmission.student_id == student_id,
                        ProjectSubmission.project_id == project.id
                    ).delete(synchronize_session='fetch')
            
            db.session.commit()
            
            return True, f"Module retake initiated. Attempt {module_progress.attempts_count}/{module_progress.max_attempts}"
            
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Module retake error: {str(e)}")
            return False, "Failed to initiate retake"
    
    @staticmethod
    def _initialize_module_progress(student_id: int, module_id: int, enrollment_id: int) -> ModuleProgress:
        """Initialize module progress for a student"""
        # Check if progress already exists to prevent duplicates
        existing_progress = ModuleProgress.query.filter_by(
            student_id=student_id,
            module_id=module_id,
            enrollment_id=enrollment_id
        ).first()
        
        if existing_progress:
            return existing_progress
        
        # Check if this is the first module in course
        module = Module.query.get(module_id)
        enrollment = Enrollment.query.get(enrollment_id)

        released_modules = []
        if module and module.course:
            released_modules = module.course.get_released_modules(
                cohort_id=enrollment.application_window_id if enrollment else None
            )
        released_ids = {m.id for m in released_modules}
        is_released = module.id in released_ids

        # Restore a module when the student has any saved lesson history in it.
        # A partial LessonCompletion record is enough to prove that the module
        # was previously accessible; checking only completed lessons could lock
        # a learner out of the exact lesson they were resuming.
        module_lesson_ids = [lesson.id for lesson in module.lessons]
        has_lesson_progress = False
        progress_count = 0
        
        if module_lesson_ids:
            progress_count = LessonCompletion.query.filter(
                LessonCompletion.student_id == student_id,
                LessonCompletion.lesson_id.in_(module_lesson_ids)
            ).count()
            has_lesson_progress = progress_count > 0
        
        # Determine initial status
        if not is_released:
            # Not released yet for this learner's cohort (drip settings, cohort
            # block, ...). Lesson history still wins so nobody loses progress.
            if has_lesson_progress:
                initial_status = 'in_progress'
                is_unlocked = True
                current_app.logger.info(
                    f"Restoring unreleased module {module_id} as in_progress "
                    f"(found {progress_count} lesson progress records)"
                )
            else:
                initial_status = 'locked'
                is_unlocked = False
        elif has_lesson_progress:
            # If student has lesson history, the module must have been unlocked before
            initial_status = 'in_progress'
            is_unlocked = True
            current_app.logger.info(
                f"Restoring module {module_id} as in_progress "
                f"(found {progress_count} lesson progress records)"
            )
        else:
            # Unlocked when every previously RELEASED module is completed.
            # Unpublished / not-yet-released predecessors must not block a
            # module the learner is allowed to start.
            ordered_released = sorted(released_modules, key=lambda m: m.order)
            prior_modules = [m for m in ordered_released if m.order < module.order]

            all_previous_completed = True
            for prev_mod in prior_modules:
                prev_progress = ModuleProgress.query.filter_by(
                    student_id=student_id,
                    module_id=prev_mod.id,
                    enrollment_id=enrollment_id
                ).first()
                if not prev_progress or prev_progress.status != 'completed':
                    all_previous_completed = False
                    break

            # First released module is always available
            if not prior_modules:
                all_previous_completed = True

            initial_status = 'unlocked' if all_previous_completed else 'locked'
            is_unlocked = all_previous_completed
        
        try:
            with db.session.begin_nested():
                progress = ModuleProgress(
                    student_id=student_id,
                    module_id=module_id,
                    enrollment_id=enrollment_id,
                    status=initial_status,
                    unlocked_at=now_local() if is_unlocked else None,
                    prerequisites_met=is_unlocked
                )
                db.session.add(progress)
                db.session.flush()
            return progress
        except IntegrityError:
            # Concurrent request already created this row — return it.
            return ModuleProgress.query.filter_by(
                student_id=student_id,
                module_id=module_id,
                enrollment_id=enrollment_id
            ).first()
    
    @staticmethod
    def _can_unlock_next_module(student_id: int, course_id: int, enrollment_id: int) -> bool:
        """Check if student can unlock the next module.

        True when at least one published module after the last completed one
        exists and is not yet completed — i.e. there is a next module whose
        prerequisites (the preceding completed modules) are satisfied.
        """
        course = Course.query.get(course_id)
        modules = course.modules.filter_by(is_published=True).order_by(
            Module.order.asc(), Module.id.asc()
        ).all()
        
        seen_completed = False
        for module in modules:
            module_progress = ModuleProgress.query.filter_by(
                student_id=student_id,
                module_id=module.id,
                enrollment_id=enrollment_id
            ).first()
            
            if module_progress and module_progress.status == 'completed':
                seen_completed = True
                continue
            # First non-completed published module: unlockable when every
            # earlier module is completed (guaranteed by loop order) and it
            # is not already finished
            return True
        
        return False
    
    @staticmethod
    def _unlock_next_module(student_id: int, completed_module_id: int, enrollment_id: int):
        """Unlock the next module after completing current one"""
        completed_module = Module.query.get(completed_module_id)
        if not completed_module:
            current_app.logger.error(f"Could not find completed module {completed_module_id}")
            return
            
        course = completed_module.course
        
        # Find next published module — drafts must not gate the sequence
        next_module = course.modules.filter(
            Module.order > completed_module.order,
            Module.is_published == True  # noqa: E712
        ).order_by(Module.order.asc(), Module.id.asc()).first()
        
        if next_module:
            current_app.logger.info(f"Attempting to unlock next module {next_module.id} ({next_module.title}) for student {student_id}")
            
            next_progress = ModuleProgress.query.filter_by(
                student_id=student_id,
                module_id=next_module.id,
                enrollment_id=enrollment_id
            ).first()
            
            if not next_progress:
                # Create the progress record if it doesn't exist.
                # Race-safe: two concurrent lesson completions can both reach
                # this branch; the unique (student, module, enrollment)
                # constraint makes the second INSERT fail. Use a SAVEPOINT so
                # the outer transaction survives, then re-query and apply the
                # same locked→unlocked transition.
                current_app.logger.info(f"Creating new ModuleProgress for module {next_module.id}")
                try:
                    with db.session.begin_nested():
                        next_progress = ModuleProgress(
                            student_id=student_id,
                            module_id=next_module.id,
                            enrollment_id=enrollment_id,
                            status='unlocked',
                            unlocked_at=now_local(),
                            prerequisites_met=True
                        )
                        db.session.add(next_progress)
                        db.session.flush()
                except IntegrityError:
                    # Lost the race — the other request created the row.
                    next_progress = ModuleProgress.query.filter_by(
                        student_id=student_id,
                        module_id=next_module.id,
                        enrollment_id=enrollment_id
                    ).first()
                    if (
                        next_progress
                        and next_progress.status in ('locked', 'not_started', None)
                    ):
                        next_progress.status = 'unlocked'
                        next_progress.unlocked_at = now_local()
                        next_progress.prerequisites_met = True
            elif next_progress.status in ('locked', 'not_started', None):
                # Unlock if currently locked or not started
                current_app.logger.info(f"Unlocking existing ModuleProgress for module {next_module.id} (was: {next_progress.status})")
                next_progress.status = 'unlocked'
                next_progress.unlocked_at = now_local()
                next_progress.prerequisites_met = True
            else:
                current_app.logger.info(f"Module {next_module.id} already has status: {next_progress.status}, not changing")
        else:
            current_app.logger.info(f"No next module found after module {completed_module_id} - this may be the last module")
    
    @staticmethod
    def _update_course_contribution_score(student_id: int, module_id: int, enrollment_id: int, commit: bool = True):
        """Update the course contribution score (10% of total grade) based on lesson scores"""
        module_progress = ModuleProgress.query.filter_by(
            student_id=student_id,
            module_id=module_id,
            enrollment_id=enrollment_id
        ).first()
        
        if module_progress:
            # A manual admin grade is authoritative; never overwrite it with
            # a recomputed lesson average.
            if getattr(module_progress, 'is_manually_graded', False):
                return
            # Calculate module score (average of all comprehensive lesson scores)
            # Each lesson score includes: reading + engagement + quiz + assignment
            module_score = module_progress.calculate_module_score()
            
            # Store as course contribution score (0-100)
            module_progress.course_contribution_score = min(100.0, module_score)
            
            # Recalculate weighted cumulative score (for passing requirements)
            module_progress.calculate_module_weighted_score()
            
            # Commit changes to database
            if commit:
                try:
                    db.session.commit()
                except Exception as e:
                    db.session.rollback()
                    current_app.logger.error(f"Failed to update course contribution score: {str(e)}")
            else:
                db.session.flush()
    
    @staticmethod
    def _suspend_student_from_course(student_id: int, module_id: int, enrollment_id: int, total_attempts: int) -> Tuple[bool, str]:
        """
        Suspend student from course due to excessive failed attempts
        
        Args:
            student_id: ID of the student
            module_id: ID of the failed module
            enrollment_id: ID of the enrollment
            total_attempts: Total attempts made
            
        Returns:
            Tuple of (success, message)
        """
        try:
            enrollment = Enrollment.query.get(enrollment_id)
            if not enrollment:
                return False, "Enrollment not found"
            
            # Check if already suspended
            existing_suspension = StudentSuspension.query.filter_by(
                student_id=student_id,
                course_id=enrollment.course_id,
                enrollment_id=enrollment_id
            ).first()
            
            if existing_suspension:
                return False, "Student already suspended from this course"
            
            # Create suspension record
            suspension = StudentSuspension(
                student_id=student_id,
                course_id=enrollment.course_id,
                enrollment_id=enrollment_id,
                failed_module_id=module_id,
                total_attempts_made=total_attempts,
                reason=f"Failed module after {total_attempts} attempts"
            )
            
            db.session.add(suspension)
            
            # Update enrollment status (optional - you might want to keep it active for appeal process)
            # enrollment.status = 'suspended'
            
            db.session.commit()
            
            return True, f"Student suspended from course. Can appeal within 30 days."
            
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Student suspension error: {str(e)}")
            return False, "Failed to suspend student"
    
    @staticmethod
    def check_student_suspension_status(student_id: int, course_id: int) -> Dict:
        """
        Check if student is suspended from a course
        
        Args:
            student_id: ID of the student
            course_id: ID of the course
            
        Returns:
            Dictionary with suspension status information
        """
        try:
            suspension = StudentSuspension.query.filter_by(
                student_id=student_id,
                course_id=course_id,
                reinstated=False
            ).first()
            
            if suspension:
                return {
                    "is_suspended": True,
                    "suspension_details": suspension.to_dict()
                }
            else:
                return {
                    "is_suspended": False,
                    "suspension_details": None
                }
                
        except Exception as e:
            current_app.logger.error(f"Suspension status check error: {str(e)}")
            return {
                "is_suspended": False,
                "suspension_details": None,
                "error": "Failed to check suspension status"
            }
    
    @staticmethod
    def submit_appeal(student_id: int, course_id: int, appeal_text: str) -> Tuple[bool, str]:
        """
        Submit an appeal for course suspension
        
        Args:
            student_id: ID of the student
            course_id: ID of the course
            appeal_text: Student's appeal text
            
        Returns:
            Tuple of (success, message)
        """
        try:
            suspension = StudentSuspension.query.filter_by(
                student_id=student_id,
                course_id=course_id,
                reinstated=False
            ).first()
            
            if not suspension:
                return False, "No active suspension found"
            
            if not suspension.can_submit_appeal():
                return False, "Appeal deadline has passed or appeal already submitted"
            
            # Submit appeal
            suspension.appeal_submitted = True
            suspension.appeal_text = appeal_text
            suspension.appeal_submitted_at = now_local()
            suspension.review_status = 'pending'
            
            db.session.commit()
            
            return True, "Appeal submitted successfully. Review will be completed within 5-7 business days."
            
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Appeal submission error: {str(e)}")
            return False, "Failed to submit appeal"
