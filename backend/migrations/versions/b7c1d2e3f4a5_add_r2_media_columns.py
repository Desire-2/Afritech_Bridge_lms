"""Add R2 media columns to courses and lessons

Revision ID: b7c1d2e3f4a5
Revises: a1b2c3d4e5f6
Create Date: 2026-12-18 00:00:00.000000

Forward-only additive migration (no columns dropped):
  courses.cover_image_key          R2 object key for uploaded cover image
  lessons.video_key                R2 object key for uploaded lesson video
  lessons.thumbnail_key            R2 object key for lesson thumbnail
  lessons.resources                JSON list of {key, filename, size, content_type}
  lessons.video_duration_seconds   known video duration (URL expiry policy)

Rollback (downgrade) drops only these columns; no data loss for any
pre-existing column. Conditional adds so the migration is safe on both
SQLite (where columns may already exist via db.create_all) and PostgreSQL.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision = 'b7c1d2e3f4a5'
down_revision = 'a1b2c3d4e5f6'
branch_labels = None
depends_on = None


COURSE_COLUMNS = [
    ('cover_image_key', sa.String(length=500)),
]

LESSON_COLUMNS = [
    ('video_key', sa.String(length=500)),
    ('thumbnail_key', sa.String(length=500)),
    ('resources', sa.Text()),
    ('video_duration_seconds', sa.Float()),
]


def upgrade():
    conn = op.get_bind()
    inspector = inspect(conn)

    course_cols = {c['name'] for c in inspector.get_columns('courses')}
    with op.batch_alter_table('courses', schema=None) as batch_op:
        for name, type_ in COURSE_COLUMNS:
            if name not in course_cols:
                batch_op.add_column(sa.Column(name, type_, nullable=True))

    lesson_cols = {c['name'] for c in inspector.get_columns('lessons')}
    with op.batch_alter_table('lessons', schema=None) as batch_op:
        for name, type_ in LESSON_COLUMNS:
            if name not in lesson_cols:
                batch_op.add_column(sa.Column(name, type_, nullable=True))


def downgrade():
    # Native DROP COLUMN (SQLite >= 3.35 and PostgreSQL both support it).
    # batch_alter_table is deliberately NOT used here: recreating the SQLite
    # `courses` table fails because an unrelated legacy column (`language`)
    # has a non-constant default, which SQLite cannot round-trip.
    conn = op.get_bind()
    inspector = inspect(conn)

    course_cols = {c['name'] for c in inspector.get_columns('courses')}
    for name, _ in COURSE_COLUMNS:
        if name in course_cols:
            op.drop_column('courses', name)

    lesson_cols = {c['name'] for c in inspector.get_columns('lessons')}
    for name, _ in LESSON_COLUMNS:
        if name in lesson_cols:
            op.drop_column('lessons', name)
