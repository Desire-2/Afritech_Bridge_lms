"""Record who paid an operating expense.

Revision ID: d4c8a2f71e93
Revises: c4d7e1a9b263
Create Date: 2026-12-02 10:00:00.000000

Additive only. Existing rows keep ``paid_by=NULL`` so their previous
collection-funded payment-method behaviour and frozen snapshots stay exactly
the same until an administrator records the real payer.
"""
from alembic import op
import sqlalchemy as sa


revision = 'd4c8a2f71e93'
down_revision = 'c4d7e1a9b263'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('expenses', sa.Column('paid_by', sa.String(length=16), nullable=True))
    op.create_index('ix_expenses_paid_by', 'expenses', ['paid_by'])


def downgrade():
    op.drop_index('ix_expenses_paid_by', table_name='expenses')
    op.drop_column('expenses', 'paid_by')
