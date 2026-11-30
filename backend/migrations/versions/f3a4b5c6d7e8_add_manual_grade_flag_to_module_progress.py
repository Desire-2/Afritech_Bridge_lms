"""Add is_manually_graded flag to module_progress.

Revision ID: f3a4b5c6d7e8
Revises: d4e5f6a7b8c9
Create Date: 2026-11-30 12:00:00.000000

Admin module grading stored ``is_manually_graded`` on the Python object without
a matching column, so SQLAlchemy discarded the flag and the next module-score
recalculation overwrote the manual grade. This adds the missing column.
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f3a4b5c6d7e8'
down_revision = 'd4e5f6a7b8c9'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    progress_columns = {
        column['name'] for column in sa.inspect(bind).get_columns('module_progress')
    }
    if 'is_manually_graded' not in progress_columns:
        with op.batch_alter_table('module_progress', schema=None) as batch_op:
            batch_op.add_column(
                sa.Column(
                    'is_manually_graded',
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                )
            )


def downgrade():
    with op.batch_alter_table('module_progress', schema=None) as batch_op:
        batch_op.drop_column('is_manually_graded')
