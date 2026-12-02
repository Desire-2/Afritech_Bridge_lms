"""Support expense modification requests.

Revision ID: f1a2b3c4d5e6
Revises: d4c8a2f71e93
Create Date: 2026-12-02 12:00:00.000000

Widens ``expenses.status`` for ``correction_requested`` and adds a dedicated
note for the reviewer's modification request. Existing rows are untouched:
they keep their current status and ``correction_note=NULL``.
"""
from alembic import op
import sqlalchemy as sa


revision = 'f1a2b3c4d5e6'
down_revision = 'd4c8a2f71e93'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('expenses', schema=None) as batch_op:
        batch_op.alter_column(
            'status',
            existing_type=sa.VARCHAR(length=16),
            type_=sa.String(length=32),
            existing_nullable=False,
        )
    with op.batch_alter_table('expenses', schema=None) as batch_op:
        batch_op.add_column(sa.Column('correction_note', sa.String(length=500), nullable=True))


def downgrade():
    with op.batch_alter_table('expenses', schema=None) as batch_op:
        batch_op.drop_column('correction_note')
    with op.batch_alter_table('expenses', schema=None) as batch_op:
        batch_op.alter_column(
            'status',
            existing_type=sa.String(length=32),
            type_=sa.VARCHAR(length=16),
            existing_nullable=False,
        )
