# Main application file for Afritec Bridge LMS
import atexit
import os
import sys
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
# DON'T CHANGE THIS !!!
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# Load environment variables FIRST before any other imports
from dotenv import load_dotenv
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BACKEND_DIR, '.env'))

# google-api-core emits a FutureWarning on startup for Python 3.10. It is an
# advisory about future support, not a runtime error, and spams every worker's
# boot log. Keep the warning filter narrow so unrelated warnings still show.
import warnings
warnings.filterwarnings(
    "ignore",
    message=r"You are using a non-supported Python version.*",
    category=FutureWarning,
)

from flask import Flask, send_from_directory, jsonify, request
from flask_jwt_extended import JWTManager, jwt_required, get_jwt_identity
from datetime import timedelta
import logging
import time
from contextlib import contextmanager
from sqlalchemy.exc import OperationalError, ProgrammingError

from src.models.user_models import db, User, Role
from src.models.course_models import (
    Course, Module, Lesson, Enrollment, Quiz, Question, Answer, Submission, Announcement,
    Assignment, AssignmentSubmission, Project, ProjectSubmission, ApplicationWindow, CohortModuleRelease
)
from src.models.quiz_progress_models import QuizAttempt, UserAnswer # Import quiz progress models
from src.models.student_models import (
    LessonCompletion,
    UserProgress,
    ModuleProgress,
    Certificate,
    StudentLessonBookmark,
) # Import student tracking models
from src.models.opportunity_models import Opportunity # Import Opportunity model
from src.models.achievement_models import (
    Achievement, UserAchievement, LearningStreak, StudentPoints, 
    Milestone, UserMilestone, Leaderboard, QuestChallenge, UserQuestProgress
) # Import achievement models
from src.models.system_settings_models import SystemSetting, SettingAuditLog, initialize_default_settings # Import system settings models
from src.models.file_models import FileComment, FileAnalysis # Import enhanced file models
from src.models.notification_models import Notification # Import notification model
from src.models.excel_grading_models import ExcelGradingResult # Import Excel AI grading model
from src.models.task_models import BackgroundTask, TaskStatus # Import background task models for multi-worker support
from src.models.grading_models import (
    Rubric, RubricCriterion, FeedbackTemplate, GradingHistory, GradingSession
)  # Import grading enhancement models
from src.models.internship_models import (
    InternshipTrack, InternshipCohort, InternshipApplication, ApplicationStatusLog, InternshipOfferLetter
) # Import internship models
from src.models.booking_models import InstructorAvailability, AvailabilityException, Booking # Import booking models
from src.models.integration_models import (  # /api/v2 integration layer
    ApiClient, ApiKey, ApiEvent, WebhookSubscription, WebhookDelivery,
    ApiIdempotencyKey, ApiAuditLog,
)
from src.models.workflow_models import (  # Autonomous course-creation workflow models
    CourseWorkflow, WorkflowTask, WorkflowEvent, TaskDependency,
    AgentRun, QualityReview, RepairAttempt, CourseGenerationVersion, AgentMemory,
)  # Import workflow engine models
from src.models.aage_models import (  # Adaptive AI Assessment & Grading Engine
    GradingProfile, RubricVersion, GradingJob, SubmissionArtifact,
    EvaluationRun, EvaluationResult, CriterionScore, EvaluationEvidence,
    GradingReview, LearningExample, EvaluatorVersion, CalibrationRun,
    CalibrationCase, GradingAuditLog, ensure_aage_schema,
)  # Import AAGE models so db.metadata knows their tables
from src.talent_passport.models import (  # Talent Passport feature tables
    TalentPassport, SkillCategory, SkillDefinition, CourseSkillMapping,
    StudentSkill, SkillEvidence, PortfolioItem, PassportVisibility,
    PassportAchievementRecord, PassportAuditEvent, ProcessedPassportEvent,
)
from src.talent_passport.routes import talent_passport_bp
from src.utils.email_utils import mail # Import the mail instance (legacy wrapper)

from src.routes.user_routes import auth_bp, user_bp, token_in_blocklist_loader
from src.routes.course_routes import course_bp, module_bp, lesson_bp, enrollment_bp, quiz_bp, submission_bp, announcement_bp
from src.routes.student_profile_routes import profile_bp  # Import profile blueprint
from src.routes.student_support_routes import support_bp  # Import student support blueprint
from src.routes.opportunity_routes import opportunity_bp # Import opportunity blueprint
from src.routes.application_routes import application_bp
from src.routes.instructor_routes import instructor_bp # Import instructor blueprint
from src.routes.instructor_settings_routes import instructor_settings_bp # Import instructor settings blueprint
from src.routes.course_creation_routes import course_creation_bp # Import course creation blueprint
from src.routes.instructor_assessment_routes import instructor_assessment_bp # Import instructor assessment blueprint (consolidated - replaced old assessment_bp)
from src.routes.dashboard_routes import dashboard_bp # Import dashboard blueprint
from src.routes.student_routes import student_bp # Import student blueprint
from src.routes.learning_routes import learning_bp # Import learning blueprint 
from src.routes.content_assignment_routes import content_assignment_bp # Import content assignment blueprint
from src.routes.achievement_routes import achievement_bp # Import achievement blueprint
from src.routes.grading_routes import grading_bp # Import grading blueprint
from src.routes.aage_routes import aage_bp # Import AAGE engine API blueprint
from src.routes.modification_routes import modification_bp # Import modification request blueprint
from src.routes.progress_routes import progress_bp # Import progress blueprint
from src.routes.certificate_routes import certificate_bp # Import certificate blueprint
from src.routes.forum_routes import forum_bp # Import forum blueprint
from src.routes.ai_agent_routes import ai_agent_bp # Import AI agent blueprint
from src.routes.workflow_routes import workflow_bp  # DB-backed workflow engine API
from src.routes.enhanced_file_routes import enhanced_file_bp # Import enhanced file routes
from src.routes.admin_routes import admin_bp # Import admin blueprint
from src.routes.admin_student_routes import admin_student_bp # Import admin student management blueprint
from src.routes.system_settings_routes import settings_bp # Import system settings blueprint
from src.routes.file_upload_routes import file_upload_bp # Import file upload blueprint
from src.routes.maintenance_routes import maintenance_bp # Import maintenance routes
from src.routes.notification_routes import notification_bp # Import notification routes
from src.routes.waitlist_routes import waitlist_bp # Import waitlist management routes
from src.routes.excel_grading_routes import excel_grading_bp # Import Excel AI grading routes
from src.routes.email_routes import email_bp # Import email preference/unsubscribe routes
from src.routes.payment_verification_routes import payment_verify_bp # Import payment verification routes
from src.blueprints.internships.routes import internships_bp # Import internship application blueprint
from src.routes.booking_routes import booking_bp # Import booking blueprint
from src.middleware.maintenance_mode import MaintenanceMode # Import maintenance middleware
from src.utils.db_health import get_pool_status, force_pool_cleanup, check_database_health  # Import DB health utilities
from src.services.background_service import background_service # Import background service for initialization
from src.services.cohort_migration_scheduler import start_cohort_migration_scheduler # Import cohort migration scheduler
from src.services.cohort_start_notification_scheduler import start_cohort_start_notification_scheduler  # Cohort start email notifications
from src.services.booking_reminder_scheduler import start_booking_reminder_scheduler  # Booking reminder scheduler
from src.services.scheduler_service import init_scheduler  # Inactivity warnings / cleanup scheduler
from flask_migrate import Migrate
from flask_cors import CORS

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler()]
)
logger = logging.getLogger(__name__)

# Create Flask app
app = Flask(__name__, static_folder=os.path.join(os.path.dirname(__file__), 'static'))

# Configure CORS for development and production
if os.environ.get('FLASK_ENV') == 'production':
    # In production, only allow explicitly configured origins. Keep the live
    # frontend as a safe fallback so a missing Render env var does not silently
    # disable CORS for every browser request. Strip whitespace and trailing
    # slashes because browser Origin values never include a trailing slash.
    configured_origins = os.environ.get('ALLOWED_ORIGINS')
    allowed_origins = [
        origin.strip().rstrip('/')
        for origin in (configured_origins.split(',') if configured_origins else [])
        if origin.strip()
    ]
    live_frontend_origin = 'https://study.afritechbridge.online'
    if live_frontend_origin not in allowed_origins:
        allowed_origins.append(live_frontend_origin)

    CORS(app, 
         resources={r"/*": {
             "origins": allowed_origins,
             "methods": ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
             "allow_headers": ["Content-Type", "Authorization", "X-Requested-With"],
             "expose_headers": ["Content-Type", "Authorization"],
             "supports_credentials": True,
             "max_age": 3600
         }})
    logger.info(f"CORS configured for production with origins: {allowed_origins}")
else:
    # In development, allow configurable origins with sensible defaults
    dev_allowed_origins = os.environ.get('DEV_ALLOWED_ORIGINS')
    if dev_allowed_origins:
        dev_allowed_origins = [origin.strip() for origin in dev_allowed_origins.split(',') if origin.strip()]
    else:
        dev_allowed_origins = [
            "http://localhost:3000", "http://localhost:3001", "http://localhost:3002",
            "http://localhost:3005", "http://localhost:5173",
            "http://192.168.0.4:3000", "http://192.168.0.4:3001",
            "http://192.168.0.4:3002", "http://192.168.0.4:3005",
            "http://192.168.0.3:3000", "http://192.168.0.3:3001",
            "http://192.168.116.116:3000", "http://192.168.116.116:3001",
            "http://192.168.116.116:3002", "http://192.168.116.116:3005",
            "http://192.168.0.4:5001", "http://localhost:5001",
            "http://localhost:51164", "http://192.168.0.5:3000", "http://192.168.0.5:3001"
        ]

    CORS(app,
         resources={r"/*": {
             "origins": dev_allowed_origins,
             "methods": ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
             "allow_headers": ["Content-Type", "Authorization", "X-Requested-With", "Accept", "Origin"],
             "expose_headers": ["Content-Type", "Authorization"],
             "supports_credentials": True,
             "max_age": 3600
         }})
    logger.info(f"CORS configured for development with origins: {dev_allowed_origins}")

# Disable strict trailing slash enforcement to prevent redirects during CORS preflight
app.url_map.strict_slashes = False

# Environment variables already loaded at top of file

# Determine environment
env = os.environ.get('FLASK_ENV', 'development')
logger.info(f"Starting application in {env} environment")

# Configuration
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY')
if not app.config['SECRET_KEY']:
    logger.warning("SECRET_KEY not set in environment! Using fallback (not secure for production)")
    app.config['SECRET_KEY'] = 'a_very_secret_key_that_should_be_in_env' if env != 'production' else None
    if env == 'production' and not app.config['SECRET_KEY']:
        raise ValueError("SECRET_KEY must be set in production environment")

# Database configuration
# Priority: DATABASE_URL from .env (if set) > environment-specific defaults
database_url = os.getenv('DATABASE_URL')

if database_url:
    # DATABASE_URL is explicitly set in .env - use it regardless of environment
    logger.info("Using DATABASE_URL from environment configuration")
    
    # Fix for SQLAlchemy 2.0+ - ensure proper dialect specification
    if database_url.startswith('postgres://'):
        database_url = database_url.replace('postgres://', 'postgresql+psycopg2://', 1)
        logger.info("Transformed database URL from postgres:// to postgresql+psycopg2://")
    elif database_url.startswith('postgresql://') and '+psycopg2' not in database_url:
        database_url = database_url.replace('postgresql://', 'postgresql+psycopg2://', 1)
        logger.info("Transformed database URL from postgresql:// to postgresql+psycopg2://")

    # Render PostgreSQL requires TLS.  Some connection strings exposed by the
    # dashboard omit the query parameter, which leaves libpq free to negotiate
    # a connection that the managed service can close during cold starts.
    parsed_database_url = urlsplit(database_url)
    render_postgresql = (
        env == 'production'
        and (
            os.getenv('RENDER', '').lower() in ('1', 'true', 'yes')
            or (parsed_database_url.hostname or '').endswith('.render.com')
        )
    )
    if database_url.startswith('postgresql') and render_postgresql:
        database_options = parse_qsl(parsed_database_url.query, keep_blank_values=True)
        if not any(key.lower() == 'sslmode' for key, _ in database_options):
            database_options.append(('sslmode', 'require'))
            database_url = urlunsplit(parsed_database_url._replace(
                query=urlencode(database_options)
            ))
            logger.info("Enabled required TLS for the production PostgreSQL connection")
    
    app.config['SQLALCHEMY_DATABASE_URI'] = database_url
    
    if 'postgresql' in database_url or 'postgres' in database_url:
        logger.info(f"Using PostgreSQL database (env: {env})")
    else:
        logger.info(f"Using custom database configuration (env: {env})")
        
elif env == 'production':
    # Production requires DATABASE_URL to be set
    raise ValueError("DATABASE_URL must be set in production environment")
    
else:
    # Development fallback: Use SQLite if DATABASE_URL not set
    db_path = os.path.join(os.path.dirname(__file__), 'instance', 'afritec_lms_db.db')
    database_url = f"sqlite:///{db_path}"
    app.config['SQLALCHEMY_DATABASE_URI'] = database_url
    logger.info(f"Using SQLite database at {database_url}")
    logger.info(f"Database file path: {db_path}")
    
    # Ensure the instance directory exists
    instance_dir = os.path.dirname(db_path)
    if not os.path.exists(instance_dir):
        os.makedirs(instance_dir)
        logger.info(f"Created instance directory: {instance_dir}")
    
    # Check if database file exists
    if os.path.exists(db_path):
        logger.info(f"Database file exists and is accessible: {os.access(db_path, os.R_OK | os.W_OK)}")

    else:
        logger.info("Database file does not exist, will be created")

app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# SQLAlchemy Engine Options for better connection handling
# Detect database type to apply appropriate configuration
is_postgresql = app.config['SQLALCHEMY_DATABASE_URI'].startswith('postgresql')

if is_postgresql:
    # Optimized for PostgreSQL with better connection handling
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        'pool_pre_ping': True,  # Test connections before using them
        'pool_recycle': 300,  # Recycle connections after 5 minutes
        'pool_size': 5,  # Increased base connections
        'max_overflow': 10,  # Increased overflow connections (total max = 15)
        'pool_timeout': 30,  # 30 second timeout for high-traffic periods
        'pool_reset_on_return': 'rollback',  # Always rollback on return to prevent locks
        'echo_pool': False,  # Disable pool logging in production
        'connect_args': {
            'connect_timeout': 30,  # 30 second connection timeout (PostgreSQL specific)
            'options': '-c statement_timeout=30000'  # 30 second query timeout
        }
    }
    logger.info("SQLAlchemy configured for PostgreSQL (pool_size=5, max_overflow=10, TOTAL=15)")
else:
    # SQLite configuration - simpler pool settings
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        'pool_pre_ping': True,  # Test connections before using them
        'pool_size': 5,  # SQLite can handle more local connections
        'max_overflow': 10,  # More overflow for development
        'pool_timeout': 30,  # 30 second timeout
        'pool_reset_on_return': 'rollback',
    }
    logger.info("SQLAlchemy configured for SQLite development (pool_size=5, max_overflow=10)")

# JWT Configuration
app.config['JWT_SECRET_KEY'] = os.getenv('JWT_SECRET_KEY')
if not app.config['JWT_SECRET_KEY']:
    logger.warning("JWT_SECRET_KEY not set in environment! Using fallback (not secure for production)")
    app.config['JWT_SECRET_KEY'] = 'another_super_secret_jwt_key' if env != 'production' else None
    if env == 'production' and not app.config['JWT_SECRET_KEY']:
        raise ValueError("JWT_SECRET_KEY must be set in production environment")
        
# Enhanced Email configuration for Brevo API
# Brevo API Key (preferred method)
app.config['BREVO_API_KEY'] = os.getenv('BREVO_API_KEY')
app.config['BREVO_SENDER_EMAIL'] = os.getenv('BREVO_SENDER_EMAIL')
app.config['BREVO_SENDER_NAME'] = os.getenv('BREVO_SENDER_NAME', 'Afritec Bridge LMS')
app.config['MAIL_SENDER_NAME'] = os.getenv('MAIL_SENDER_NAME', 'Afritec Bridge LMS')

# Legacy email configuration (fallback for SMTP)
app.config['MAIL_SERVER'] = os.getenv('MAIL_SERVER', 'smtp.gmail.com')
app.config['MAIL_PORT'] = int(os.getenv('MAIL_PORT', 587))
app.config['MAIL_USE_TLS'] = os.getenv('MAIL_USE_TLS', 'True').lower() in ('true', 'yes', '1')
app.config['MAIL_USE_SSL'] = os.getenv('MAIL_USE_SSL', 'False').lower() in ('true', 'yes', '1')
app.config['MAIL_USERNAME'] = os.getenv('MAIL_USERNAME')
app.config['MAIL_PASSWORD'] = os.getenv('MAIL_PASSWORD')
app.config['MAIL_DEFAULT_SENDER'] = os.getenv('MAIL_DEFAULT_SENDER', 'noreply@afritecbridge.online')

# Frontend URL for email links
app.config['FRONTEND_URL'] = os.getenv('FRONTEND_URL', 'http://localhost:3000')

# Backend URL for email images (used for logo in emails)
app.config['BACKEND_URL'] = os.getenv('BACKEND_URL', os.getenv('RENDER_EXTERNAL_URL', 'http://localhost:5000'))

# =====================
# LOGO SERVING ENDPOINT
# =====================

@app.route('/api/v1/logo')
def serve_logo():
    """Serve the institution logo image for use in email headers."""
    logo_path = os.path.join(app.static_folder or '', 'images', 'logo.jpg')
    if os.path.exists(logo_path):
        return send_from_directory(os.path.dirname(logo_path), 'logo.jpg')
    return jsonify({"error": "Logo not found"}), 404


# Admin email for notifications
app.config['ADMIN_EMAIL'] = os.getenv('ADMIN_EMAIL')
app.config['ENABLE_SCHEDULERS'] = os.getenv(
    'ENABLE_SCHEDULERS',
    'true' if env == 'production' else 'false'
).lower() in ('true', '1', 'yes')

# Background scheduler that runs the inactivity / cleanup / warning jobs
# (see src/services/scheduler_service.py). Defaults to ENABLE_SCHEDULERS.
app.config['START_BACKGROUND_SCHEDULER'] = os.getenv(
    'START_BACKGROUND_SCHEDULER',
    'true' if app.config['ENABLE_SCHEDULERS'] else 'false'
).lower() in ('true', '1', 'yes')

# ⚠️ Allows the weekly job to auto-delete accounts inactive for 30+ days.
# Off by default: destructive and not reversible.
app.config['AUTO_DELETE_INACTIVE_USERS'] = os.getenv(
    'AUTO_DELETE_INACTIVE_USERS', 'false'
).lower() in ('true', '1', 'yes')

# Check email service configuration
brevo_configured = bool(
    app.config.get('BREVO_API_KEY') and app.config.get('BREVO_SENDER_EMAIL')
)
smtp_configured = bool(
    app.config.get('MAIL_USERNAME') and app.config.get('MAIL_PASSWORD')
)
if brevo_configured:
    logger.info("🚀 Brevo API key found - enhanced email service will be used")
elif smtp_configured:
    logger.info("📧 SMTP email configuration found - fallback mode enabled")
else:
    logger.warning("⚠️ No email configuration found (Brevo API key or SMTP credentials)")
    logger.warning("📧 Email sending will be disabled - check your .env file")
    logger.warning("   Add BREVO_API_KEY for best performance, or MAIL_USERNAME/MAIL_PASSWORD for SMTP fallback")

app.config['JWT_ACCESS_TOKEN_EXPIRES'] = timedelta(hours=int(os.getenv('JWT_ACCESS_TOKEN_EXPIRES_HOURS', 12)))
app.config['JWT_REFRESH_TOKEN_EXPIRES'] = timedelta(days=int(os.getenv('JWT_REFRESH_TOKEN_EXPIRES_DAYS', 90)))
app.config["JWT_TOKEN_LOCATION"] = ["headers"]
app.config["JWT_BLOCKLIST_ENABLED"] = True
app.config["JWT_BLOCKLIST_TOKEN_CHECKS"] = ["access", "refresh"]

# Initialize extensions
db.init_app(app)
migrate = Migrate(app, db)  # Flask-Migrate for Alembic migration support
jwt = JWTManager(app)

# Initialize enhanced email service (Brevo + legacy compatibility).
# LegacyMailWrapper delegates to the same service, so initialize it once.
mail.init_app(app)

@jwt.user_identity_loader
def user_identity_loader(user_id):
    return user_id

@jwt.user_lookup_loader
def user_lookup_callback(_jwt_header, jwt_data):
    identity = jwt_data["sub"]
    return User.query.filter_by(id=identity).one_or_none()

@jwt.token_in_blocklist_loader
def check_if_token_in_blocklist(jwt_header, jwt_payload):
    return token_in_blocklist_loader(jwt_header, jwt_payload)

# Register Blueprints
app.register_blueprint(auth_bp)
app.register_blueprint(user_bp)
app.register_blueprint(course_bp)
app.register_blueprint(module_bp)
app.register_blueprint(lesson_bp)
app.register_blueprint(enrollment_bp)
app.register_blueprint(quiz_bp)
app.register_blueprint(submission_bp)
app.register_blueprint(announcement_bp)
app.register_blueprint(opportunity_bp) # Register opportunity blueprint
app.register_blueprint(instructor_bp) # Register instructor blueprint
app.register_blueprint(course_creation_bp) # Register course creation blueprint
app.register_blueprint(instructor_assessment_bp) # Register instructor assessment blueprint (consolidated endpoint - OLD assessment_bp removed)
app.register_blueprint(dashboard_bp) # Register dashboard blueprint
app.register_blueprint(student_bp) # Register student blueprint
app.register_blueprint(profile_bp) # Register student profile blueprint
app.register_blueprint(support_bp, url_prefix='/api/v1/student/support') # Register student support blueprint
app.register_blueprint(learning_bp) # Register learning blueprint
app.register_blueprint(content_assignment_bp) # Register content assignment blueprint
app.register_blueprint(achievement_bp) # Register achievement blueprint
app.register_blueprint(grading_bp) # Register grading blueprint
app.register_blueprint(aage_bp) # Register AAGE engine API blueprint
app.register_blueprint(modification_bp, url_prefix='/api/v1/modification') # Register modification request blueprint
app.register_blueprint(progress_bp) # Register progress blueprint
app.register_blueprint(certificate_bp) # Register certificate blueprint
app.register_blueprint(forum_bp) # Register forum blueprint
app.register_blueprint(ai_agent_bp) # Register AI agent blueprint
app.register_blueprint(workflow_bp)  # Register workflow engine API
app.register_blueprint(enhanced_file_bp) # Register enhanced file routes
app.register_blueprint(application_bp) # Register application blueprint
app.register_blueprint(admin_bp) # Register admin blueprint
app.register_blueprint(admin_student_bp) # Register admin student management blueprint
app.register_blueprint(settings_bp) # Register system settings blueprint
app.register_blueprint(file_upload_bp) # Register file upload blueprint
app.register_blueprint(maintenance_bp) # Register maintenance routes (public endpoints)
app.register_blueprint(notification_bp) # Register notification routes
app.register_blueprint(waitlist_bp) # Register waitlist management routes
app.register_blueprint(excel_grading_bp) # Register Excel AI grading routes
app.register_blueprint(email_bp) # Register email preference/unsubscribe routes
app.register_blueprint(payment_verify_bp) # Register payment verification routes
app.register_blueprint(internships_bp) # Register internship application blueprint
app.register_blueprint(instructor_settings_bp) # Register instructor settings blueprint
app.register_blueprint(booking_bp) # Register booking blueprint
app.register_blueprint(talent_passport_bp) # Register Talent Passport API blueprint

# Mount the /api/v2 integration API (blueprint, request middleware, docs
# aliases). Kept after the legacy registrations so /api/v1 routing is
# established first and the two surfaces cannot shadow each other.
from src.api import init_app as init_integration_api
init_integration_api(app)

# Initialize maintenance mode middleware - MUST BE AFTER BLUEPRINT REGISTRATION
maintenance_mode = MaintenanceMode(app)
logger.info("Maintenance mode middleware initialized and active")

# Importing the Flask app is part of every Alembic command. Do not run normal
# startup database seeding or background schedulers while the migration tool is
# loading the application, especially against a fresh database.
RUNNING_FLASK_DB_CLI = 'db' in sys.argv[1:]
RUNNING_DB_UPGRADE = RUNNING_FLASK_DB_CLI and 'upgrade' in sys.argv[1:]


def _database_has_no_tables():
    """True only for a completely fresh database (no schema at all)."""
    try:
        from sqlalchemy import inspect as _inspect
        return not _inspect(db.engine).get_table_names()
    except Exception:
        return False


def _execute_schema_ddl(bind, statement):
    """Execute DDL on an Engine or on an already-open Connection.

    When a Connection is supplied (the advisory-lock path), the statement and
    the lock share one session; committing here keeps the session-level
    advisory lock but releases the DDL transaction immediately.
    """
    if hasattr(bind, "execute") and hasattr(bind, "commit"):
        bind.execute(statement)
        bind.commit()
        return
    with bind.begin() as conn:
        conn.execute(statement)


def _auto_migrate_missing_columns(bind=None):
    """
    Auto-add columns from models that are missing in the schema.

    ``bind`` may be an Engine or an already-open Connection. Passing the
    advisory-locked connection keeps these ALTER statements inside the same
    PostgreSQL session as the lock instead of opening unlocked connections.
    """
    bind = bind or db.engine
    try:
        import sqlalchemy as sa
        from sqlalchemy import inspect
        inspector = inspect(db.engine)

        # ── course_applications ────────────────────────────────────────
        existing = {c['name'] for c in inspector.get_columns('course_applications')}
        additions = {
            'skill_profile_key': sa.Column('skill_profile_key', sa.String(50), nullable=True),
            'has_used_tool': sa.Column('has_used_tool', sa.Boolean, nullable=True),
            'tool_skill_level': sa.Column('tool_skill_level', sa.String(100), nullable=True),
            'tool_tasks_done': sa.Column('tool_tasks_done', sa.Text, nullable=True),
            'skill_open_answer': sa.Column('skill_open_answer', sa.Text, nullable=True),
            'current_section': sa.Column('current_section', sa.Integer, nullable=True),
        }
        missing = {k: v for k, v in additions.items() if k not in existing}
        if missing:
            logger.info(f"🔧 Auto-migrating missing columns in course_applications: {list(missing.keys())}")
            for col_name, col in missing.items():
                _execute_schema_ddl(bind, sa.text(
                    f"ALTER TABLE course_applications ADD COLUMN {col_name} "
                    f"{col.type.compile(bind.dialect)}"
                ))
    except Exception as e:
        logger.warning(f"⚠️ Auto-migration skipped (non-fatal): {e}")

    # ── user_ai_settings (per-user NVIDIA keys/overrides) ───────────────
    try:
        import sqlalchemy as sa
        from sqlalchemy import inspect
        inspector = inspect(db.engine)
        existing = {c['name'] for c in inspector.get_columns('user_ai_settings')}
        additions = {
            'nvidia_api_key': sa.Column('nvidia_api_key', sa.String(500), nullable=True),
            'nvidia_model_name': sa.Column('nvidia_model_name', sa.String(200), nullable=True),
        }
        missing = {k: v for k, v in additions.items() if k not in existing}
        if missing:
            logger.info(f"🔧 Auto-migrating missing columns in user_ai_settings: {list(missing.keys())}")
            for col_name, col in missing.items():
                _execute_schema_ddl(bind, sa.text(
                    f"ALTER TABLE user_ai_settings ADD COLUMN {col_name} "
                    f"{col.type.compile(bind.dialect)}"
                ))
    except Exception as e:
        logger.warning(f"⚠️ user_ai_settings auto-migration skipped (non-fatal): {e}")

    # ── module_progress (project scores were never persisted) ────────────
    try:
        import sqlalchemy as sa
        from sqlalchemy import inspect
        inspector = inspect(db.engine)
        existing = {c['name'] for c in inspector.get_columns('module_progress')}
        additions = {
            'project_score': sa.Column('project_score', sa.Float(), nullable=True),
        }
        missing = {k: v for k, v in additions.items() if k not in existing}
        if missing:
            logger.info(f"🔧 Auto-migrating missing columns in module_progress: {list(missing.keys())}")
            for col_name, col in missing.items():
                _execute_schema_ddl(bind, sa.text(
                    f"ALTER TABLE module_progress ADD COLUMN {col_name} "
                    f"{col.type.compile(bind.dialect)}"
                ))
    except Exception as e:
        logger.warning(f"⚠️ module_progress auto-migration skipped (non-fatal): {e}")

    # ── project_submissions (per-student/team revision state) ──────────────
    # Deployments that start gunicorn without running `flask db upgrade` still
    # need these model columns: every ORM read of ProjectSubmission selects
    # them explicitly, so one missing column turns module scoring into a 500.
    try:
        import sqlalchemy as sa
        from sqlalchemy import inspect
        inspector = inspect(db.engine)
        existing = {c['name'] for c in inspector.get_columns('project_submissions')}
        additions = {
            'modification_requested': sa.Column('modification_requested', sa.Boolean(), nullable=True),
            'modification_request_reason': sa.Column('modification_request_reason', sa.Text(), nullable=True),
            'modification_requested_at': sa.Column('modification_requested_at', sa.DateTime(), nullable=True),
            'modification_requested_by': sa.Column('modification_requested_by', sa.Integer(), nullable=True),
            'can_resubmit': sa.Column('can_resubmit', sa.Boolean(), nullable=True),
        }
        missing = {k: v for k, v in additions.items() if k not in existing}
        if missing:
            logger.info(f"🔧 Auto-migrating missing columns in project_submissions: {list(missing.keys())}")
            for col_name, col in missing.items():
                _execute_schema_ddl(bind, sa.text(
                    f"ALTER TABLE project_submissions ADD COLUMN {col_name} "
                    f"{col.type.compile(bind.dialect)}"
                ))
            # Dialect-safe literal: PostgreSQL rejects the integer 0 for a
            # boolean column, while older SQLite needs 0/1.
            false_literal = str(sa.false().compile(dialect=bind.dialect))
            for col_name in ('modification_requested', 'can_resubmit'):
                if col_name in missing:
                    _execute_schema_ddl(bind, sa.text(
                        f"UPDATE project_submissions SET {col_name} = {false_literal} "
                        f"WHERE {col_name} IS NULL"
                    ))

        # file_path now holds the Vercel Blob metadata array (same shape as an
        # assignment's file_url). Widen the old VARCHAR(500) column in place;
        # production boots without `flask db upgrade`, so the Alembic revision
        # alone would not protect long Blob URLs from being truncated.
        if getattr(bind, 'dialect', None) and bind.dialect.name == 'postgresql':
            file_path_column = next(
                (c for c in inspector.get_columns('project_submissions')
                 if c['name'] == 'file_path'),
                None,
            )
            declared_length = getattr(
                file_path_column.get('type') if file_path_column else None,
                'length',
                None,
            )
            if declared_length is not None and declared_length < 1000:
                logger.info("🔧 Widening project_submissions.file_path to TEXT")
                _execute_schema_ddl(bind, sa.text(
                    "ALTER TABLE project_submissions "
                    "ALTER COLUMN file_path TYPE TEXT"
                ))
    except Exception as e:
        logger.warning(f"⚠️ project_submissions auto-migration skipped (non-fatal): {e}")

    # (Add more table checks here as needed in the future)

# Managed Postgres drops the TLS handshake often enough — cold starts, idle
# wake-ups, DNS round-robin across Render's A records — that a single attempt
# at boot turns a survivable blip into a dead worker.
BOOT_DB_ATTEMPTS = 3
BOOT_DB_BACKOFF_SECONDS = 2.0


def _with_db_retry(operation, description,
                   attempts=BOOT_DB_ATTEMPTS,
                   backoff=BOOT_DB_BACKOFF_SECONDS):
    """Run a boot-time DB operation, retrying transient connect failures.

    Rolls the session back between attempts (a session left mid-failure is
    poisoned) and drops the pool once the attempts are exhausted, so a
    half-open TLS connection cannot keep failing later requests. Re-raises the
    final error so the caller decides whether it is fatal.
    """
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except (ProgrammingError, OperationalError, TimeoutError) as exc:
            try:
                db.session.rollback()
            except Exception:
                pass
            if attempt == attempts:
                try:
                    db.engine.dispose()
                except Exception:
                    pass
                raise
            delay = backoff * attempt
            logger.warning(
                f"⚠️ {description} failed (attempt {attempt}/{attempts}), "
                f"retrying in {delay:.0f}s: {type(exc).__name__}: {exc}"
            )
            time.sleep(delay)


_ADVISORY_LOCK_ID = 7412345
_ADVISORY_LOCK_WAIT_SECONDS = 60


@contextmanager
def _schema_advisory_lock(conn):
    """
    Serialize cross-process schema DDL behind a PostgreSQL session advisory
    lock, without ever blocking a statement.

    The previous `SELECT pg_advisory_lock(...)` *waits* for a free lock, and
    every engine connection carries `-c statement_timeout=30000` — so a
    contended boot was cancelled after 30s with "QueryCanceled: canceling
    statement due to statement timeout [SELECT pg_advisory_lock(7412345)]".
    Probing with pg_try_advisory_lock() in a short loop makes each statement
    return immediately: the boot *waits* (up to _ADVISORY_LOCK_WAIT_SECONDS,
    rolling back between probes so the session never idles in transaction)
    and only then reports the lock as busy — a TimeoutError, which
    _with_db_retry/_bootstrap_schema already treat as non-fatal.  PostgreSQL
    releases the lock on its own if the holding session dies.
    """
    from sqlalchemy import text as _text

    deadline = time.monotonic() + _ADVISORY_LOCK_WAIT_SECONDS
    while True:
        acquired = conn.execute(
            _text("SELECT pg_try_advisory_lock(:lock_id)"),
            {"lock_id": _ADVISORY_LOCK_ID},
        ).scalar()
        if acquired:
            break
        conn.rollback()
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"schema advisory lock {_ADVISORY_LOCK_ID} still held after "
                f"{_ADVISORY_LOCK_WAIT_SECONDS}s"
            )
        time.sleep(1)
    try:
        yield
    finally:
        try:
            conn.execute(
                _text("SELECT pg_advisory_unlock(:lock_id)"),
                {"lock_id": _ADVISORY_LOCK_ID},
            )
        except Exception as exc:
            logger.warning(
                f"Schema advisory unlock failed (the session closes anyway): {exc}"
            )


def _bootstrap_schema():
    """
    Create any missing tables (checkfirst — never alters existing tables).

    Two guards keep this from ever breaking a boot or a deployment:
      * On PostgreSQL, workers serialize behind a session advisory lock so
        concurrent boots (e.g. several gunicorn workers restarting at the
        same time, or a deploy overlapping a running instance) cannot race
        CREATE TABLE and die with "relation ... already exists". The DDL is
        executed on the locked connection so the lock and the writes share
        one session. The lock is acquired by polling pg_try_advisory_lock
        (_schema_advisory_lock) because a blocking pg_advisory_lock wait is
        cancelled by the engine-wide 30s statement timeout; a lock still
        busy after _ADVISORY_LOCK_WAIT_SECONDS is treated as "another
        worker is already doing it".
      * DDL races / transient schema errors are logged and swallowed — a
        missing table is Alembic's job (`flask db upgrade`), never a reason
        to refuse to boot. Transient connect failures are retried first (see
        _with_db_retry); if the database stays unreachable the app still boots
        and /api/v1/health/db reports 503 until it recovers, instead of every
        worker dying on an import-time query.
    """
    def _run():
        if is_postgresql:
            with db.engine.connect() as conn:
                with _schema_advisory_lock(conn):
                    db.metadata.create_all(bind=conn, checkfirst=True)
                    # PostgreSQL DDL is transactional: without an explicit
                    # commit the created tables are rolled back when the
                    # connection returns to the pool, so every boot on a
                    # database missing a new table silently created nothing.
                    conn.commit()
        else:
            db.create_all()

    try:
        _with_db_retry(_run, 'Schema bootstrap')
    except (ProgrammingError, OperationalError, TimeoutError) as e:
        logger.warning(
            f"⚠️ Schema bootstrap skipped (non-fatal): {type(e).__name__}: {e}"
        )


with app.app_context():
    # ── Fresh-database bootstrap ──────────────────────────────────────────
    # The historical migration chain is alter-only: it assumes the base tables
    # were created by create_all() at boot. On a genuinely empty database the
    # first batch_alter_table() therefore fails with NoSuchTableError, and
    # later revisions assume many other create_all-only tables as well.
    # For a brand-new database only, create the model-authoritative schema and
    # stamp the Alembic head before the upgrade command runs. Existing
    # databases (including legacy create_all-only ones with no alembic_version)
    # are never stamped and continue through the real migration chain.
    if RUNNING_DB_UPGRADE and _database_has_no_tables():
        logger.info("Fresh database detected; bootstrapping model schema and stamping Alembic head")
        db.metadata.create_all(bind=db.engine)
        ensure_aage_schema(db.engine, logger)
        from flask_migrate import stamp as _alembic_stamp
        _alembic_stamp()
        logger.info("Fresh database bootstrap complete")

    # ── Schema bootstrap ──────────────────────────────────────────────────
    # Skip normal DDL while running `flask db ...` migration commands
    # (covers `flask db ...`, `python -m flask db ...` and
    # `flask --app main db ...`): Alembic owns the schema then. The narrow
    # fresh-database bootstrap above is the only exception.
    if not RUNNING_FLASK_DB_CLI:
        _bootstrap_schema()

        # _auto_migrate_missing_columns() issues raw ALTER TABLE statements.
        # On PostgreSQL every gunicorn worker would otherwise run them
        # concurrently on boot (duplicate-column / lock races), so the DDL is
        # serialized behind the same session advisory lock _bootstrap_schema
        # uses for CREATE TABLE. Alembic migrations remain the primary schema
        # mechanism (`flask db upgrade`), but deployments whose build/start
        # command never runs Alembic still need this self-heal: a newly
        # shipped model column that the production table lacks turns every
        # query against that table into a 500 (e.g. module_progress
        # .project_score). Every block inspects the schema first, so this is
        # a no-op once the column exists — and migration b8c9d0e1f2a3 is
        # guarded the same way, so the two paths cannot collide.
        if is_postgresql:
            try:
                with db.engine.connect() as lock_conn:
                    with _schema_advisory_lock(lock_conn):
                        _auto_migrate_missing_columns(lock_conn)
                        ensure_aage_schema(lock_conn, logger)
            except Exception as e:
                logger.warning(f"⚠️ Column auto-migration skipped (non-fatal): {e}")
        else:
            _auto_migrate_missing_columns()
            ensure_aage_schema(db.engine, logger)

    if not RUNNING_FLASK_DB_CLI:
        def _seed_core_roles():
            if not Role.query.filter_by(name='student').first():
                db.session.add(Role(name='student'))
            if not Role.query.filter_by(name='instructor').first():
                db.session.add(Role(name='instructor'))
            if not Role.query.filter_by(name='admin').first():
                db.session.add(Role(name='admin'))
            if not Role.query.filter_by(name='intern').first():
                db.session.add(Role(name='intern'))
            db.session.commit()

        # Was an unguarded query: one transient TLS failure killed the whole
        # worker at import, even though the bootstrap above had already
        # decided an unreachable database was non-fatal.
        try:
            _with_db_retry(_seed_core_roles, 'Core role seeding')
        except (ProgrammingError, OperationalError, TimeoutError) as e:
            db.session.rollback()
            logger.error(
                "❌ Core role seeding skipped — database unreachable at boot. "
                "The app will start, but DB-backed requests and "
                "/api/v1/health/db will fail until the database recovers. "
                f"{type(e).__name__}: {e}"
            )

        # Initialize default system settings
        try:
            _with_db_retry(initialize_default_settings, 'System settings initialization')
            logger.info("✅ System settings initialized successfully")
        except (ProgrammingError, OperationalError, TimeoutError) as e:
            db.session.rollback()
            logger.error(
                "❌ System settings initialization skipped — database unreachable at boot: "
                f"{type(e).__name__}: {e}"
            )
        except Exception as e:
            logger.error(f"❌ Failed to initialize system settings: {str(e)}")

# Start scheduled cohort migration job only when enabled.
if not RUNNING_FLASK_DB_CLI:
    start_cohort_migration_scheduler(app)

# Start cohort-start email notification scheduler (notifies students when their cohort begins)
if not RUNNING_FLASK_DB_CLI:
    start_cohort_start_notification_scheduler(app)

# Start booking reminder scheduler (24h + 1h reminders for confirmed sessions)
if not RUNNING_FLASK_DB_CLI:
    start_booking_reminder_scheduler(app)

# Start inactivity/cleanup scheduler (inactivity warnings, deactivation
# warnings, daily/weekly cleanup, activity stats)
if not RUNNING_FLASK_DB_CLI:
    init_scheduler(app)

# ---------------------------------------------------------------------------
# AAGE in-process grading worker
# ---------------------------------------------------------------------------
# The GradingJob row is the queue.  Without a worker, /grading/start leaves
# jobs queued forever, so production starts one bounded daemon worker here.
# Tests, the Flask db CLI and the reloader parent must never spawn it.
_aage_worker_thread = None


def _aage_worker_enabled():
    if RUNNING_FLASK_DB_CLI:
        return False
    if app.config.get("TESTING") or os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    if "pytest" in sys.modules:
        return False
    enabled = os.environ.get("AAGE_WORKER_ENABLED", "true").strip().lower()
    if enabled not in ("1", "true", "yes", "on"):
        return False
    # Under `python main.py` the Werkzeug reloader imports this module twice;
    # only the child process (WERKZEUG_RUN_MAIN=true) should run a worker.
    if __name__ == "__main__" and env != "production":
        use_reloader = os.environ.get("DISABLE_RELOADER") != "true"
        if use_reloader and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
            return False
    return True


def start_aage_worker(application=None):
    """Start the AAGE worker once and recover jobs abandoned at restart."""
    global _aage_worker_thread
    if _aage_worker_thread is not None and _aage_worker_thread.is_alive():
        return _aage_worker_thread
    if not _aage_worker_enabled():
        logger.info("AAGE worker disabled (test/CLI/reloader/environment)")
        return None

    from src.services.aage import jobs as aage_jobs
    from src.services.aage.constants import STALE_LOCK_SECONDS

    target = application or app
    try:
        recovery_timeout = int(os.environ.get(
            "AAGE_WORKER_RECOVERY_TIMEOUT_SECONDS", STALE_LOCK_SECONDS))
    except (TypeError, ValueError):
        recovery_timeout = STALE_LOCK_SECONDS
    try:
        poll_interval = float(os.environ.get("AAGE_WORKER_POLL_SECONDS", "2"))
    except (TypeError, ValueError):
        poll_interval = 2.0
    poll_interval = max(0.25, min(60.0, poll_interval))

    try:
        with target.app_context():
            recovered = aage_jobs.recover_stale(
                limit=50, timeout_seconds=recovery_timeout)
            if recovered:
                logger.warning("AAGE startup recovered %s stale job(s)",
                               recovered)
    except Exception:
        # A recovery failure (e.g. DB still warming up) must not prevent the
        # worker from starting; the loop retries recovery itself.
        logger.exception("AAGE startup stale-job recovery failed")

    _aage_worker_thread = aage_jobs.start_worker(
        target, poll_interval=poll_interval)
    atexit.register(aage_jobs.stop_worker, _aage_worker_thread)
    logger.info("AAGE worker started (poll=%.2fs)", poll_interval)
    return _aage_worker_thread


if not RUNNING_FLASK_DB_CLI:
    try:
        start_aage_worker(app)
    except Exception:
        logger.exception("AAGE worker startup failed; jobs remain queued")

# Request lifecycle hooks for connection management
@app.teardown_appcontext
def shutdown_session(exception=None):
    """
    Ensure database sessions are properly closed after each request
    This prevents connection leaks and pool exhaustion
    """
    db.session.remove()

@app.after_request
def after_request(response):
    """
    Cleanup after each request to prevent connection leaks.
    CRITICAL: Always remove session to return connection to pool.

    NOTE: The commit stays UNCONDITIONAL on success responses. Many routes
    in this codebase rely on the implicit commit after 2xx, and SQLAlchemy's
    session.dirty/new/deleted collections are only accurate after a flush —
    gating the commit on them would silently drop legitimate writes.
    """
    try:
        # Commit only successful responses (2xx). Roll back on errors to
        # avoid persisting partial work from a failed request.
        if 200 <= response.status_code < 300:
            db.session.commit()
        else:
            db.session.rollback()
    except Exception as e:
        logger.error(f"Error in after_request commit: {e}")
        db.session.rollback()
    finally:
        # CRITICAL: Remove session to return connection to pool
        db.session.remove()
    return response

@app.route('/', defaults={'path': ''})
@app.route('/<path:path>')
def serve(path):
    # Return JSON 404 for any unmatched /api/ paths instead of serving HTML.
    # This prevents the frontend from receiving HTML when a backend route
    # hasn't been deployed yet (catch-all was serving index.html for API paths).
    if path.startswith('api/'):
        return jsonify({"error": "API endpoint not found", "path": f"/{path}"}), 404

    static_folder_path = app.static_folder
    if static_folder_path is None:
        return jsonify({"error": "Static folder not configured"}), 404

    if path != "" and os.path.exists(os.path.join(static_folder_path, path)):
        return send_from_directory(static_folder_path, path)
    else:
        index_path = os.path.join(static_folder_path, 'index.html')
        if os.path.exists(index_path):
            return send_from_directory(static_folder_path, 'index.html')
        else:
            if path == "":
                return jsonify({"message": "Welcome to Afritec Bridge LMS API"}), 200
            return jsonify({"error": "File not found"}), 404


# =====================
# DATABASE HEALTH MONITORING ENDPOINTS
# =====================

@app.route('/api/v1/health', methods=['GET'])
def liveness_check():
    """Lightweight liveness probe, safe to call from the login page.

    The frontend pings this once when the login form loads so that a sleeping
    host (e.g. a free-tier instance) starts booting while the user types their
    credentials, instead of the first login request paying the full cold-start
    penalty.
    """
    return jsonify({
        "status": "ok",
        "service": "afritech-bridge-lms",
    }), 200


@app.route('/api/v1/health/db', methods=['GET'])
def health_check():
    """Database health check endpoint"""
    try:
        is_healthy = check_database_health(db)
        pool_status = get_pool_status(db)
        
        return jsonify({
            "status": "healthy" if is_healthy else "unhealthy",
            "database": "connected" if is_healthy else "disconnected",
            "pool": pool_status,
            "timestamp": os.environ.get('RENDER_GIT_COMMIT', 'development')
        }), 200 if is_healthy else 503
    except Exception as e:
        return jsonify({
            "status": "error",
            "error": str(e)
        }), 500


@app.route('/api/v1/health/db/pool-status', methods=['GET'])
def pool_status_endpoint():
    """Get detailed connection pool status"""
    try:
        pool_status = get_pool_status(db)
        return jsonify(pool_status), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/v1/health/db/force-cleanup', methods=['POST'])
@jwt_required()
def force_cleanup_endpoint():
    """
    EMERGENCY ONLY: Force cleanup of connection pool
    Use when pool is exhausted and needs reset
    """
    try:
        current_user = db.session.get(User, get_jwt_identity())
        if not current_user or not current_user.role or current_user.role.name.lower() != 'admin':
            return jsonify({"error": "Admin access required"}), 403
        
        result = force_pool_cleanup(db)
        return jsonify(result), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500

if __name__ == '__main__':
    # In development, run with debug mode
    port = int(os.environ.get('PORT', 5000))
    debug_mode = os.environ.get('FLASK_ENV') != 'production'
    
    # Allow disabling auto-reload for testing AI generation
    use_reloader = debug_mode and os.environ.get('DISABLE_RELOADER') != 'true'
    
    app.run(
        host='0.0.0.0', 
        port=port, 
        debug=debug_mode,
        use_reloader=use_reloader
    )
