"""barcode registry + guided bulk stock intake

Two tables back the variation-level barcode workflow:

* ``shop_barcode_identifiers`` — a DB-level unique registry for codes the shop
  mints itself. Product/variant barcode columns stay non-unique so shared
  manufacturer GTINs keep working; generated codes get this extra guarantee so
  one variation can never be pointed at another variation's barcode.
* ``shop_stock_intakes`` / ``shop_stock_intake_items`` — the audit document
  behind a guided mixed receipt that is not tied to a purchase order. Stock
  still moves only through the existing ledger; these rows record what was
  received, at what cost, under which printed barcode.

Nothing existing is rewritten: no barcode is regenerated, no SKU is changed.

Fresh installations are a special case: revision ``c7f3a9d21b45`` bootstraps
every ``shop_*`` table from SQLAlchemy metadata with ``checkfirst``. Because
those models now include the three tables below, a from-scratch ``flask db
upgrade`` already has them by the time this revision runs. Each step therefore
checks the inspector first instead of assuming the table is absent; upgrades of
a live database (where the tables really are missing) still create them, and
indexes are ensured either way.

Revision ID: b8e4c1f92d30
Revises: f1a2b3c4d5e6
Create Date: 2026-12-02
"""
from alembic import op
import sqlalchemy as sa

revision = 'b8e4c1f92d30'
down_revision = 'f1a2b3c4d5e6'
branch = None


def _has_table(name):
    return name in sa.inspect(op.get_bind()).get_table_names()


def _ensure_index(table, name, columns, unique=False):
    existing = {index['name'] for index in
                sa.inspect(op.get_bind()).get_indexes(table)}
    if name not in existing:
        op.create_index(name, table, columns, unique=unique)


def upgrade():
    if not _has_table('shop_barcode_identifiers'):
        op.create_table(
            'shop_barcode_identifiers',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('barcode', sa.String(length=64), nullable=False),
            sa.Column('barcode_format', sa.String(length=32)),
            sa.Column('barcode_type', sa.String(length=16), nullable=False,
                      server_default='internal'),
            sa.Column('product_id', sa.Integer(),
                      sa.ForeignKey('shop_products.id'), nullable=False),
            sa.Column('variant_id', sa.Integer(),
                      sa.ForeignKey('shop_product_variants.id')),
            sa.Column('source', sa.String(length=32), nullable=False,
                      server_default='generated'),
            sa.Column('created_by', sa.Integer(), sa.ForeignKey('users.id')),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        )
    _ensure_index('shop_barcode_identifiers',
                  'ix_shop_barcode_identifiers_id', ['id'])
    _ensure_index('shop_barcode_identifiers',
                  'ix_shop_barcode_identifiers_barcode', ['barcode'],
                  unique=True)
    _ensure_index('shop_barcode_identifiers',
                  'ix_shop_barcode_identifiers_product_id', ['product_id'])
    _ensure_index('shop_barcode_identifiers',
                  'ix_shop_barcode_identifiers_variant_id', ['variant_id'])

    if not _has_table('shop_stock_intakes'):
        op.create_table(
            'shop_stock_intakes',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('intake_number', sa.String(length=32), nullable=False),
            sa.Column('branch_id', sa.Integer(), sa.ForeignKey('branches.id'),
                      nullable=False),
            sa.Column('supplier_id', sa.Integer(),
                      sa.ForeignKey('shop_suppliers.id')),
            sa.Column('source', sa.String(length=32), nullable=False,
                      server_default='bulk_entry'),
            sa.Column('status', sa.String(length=32), nullable=False,
                      server_default='posted'),
            sa.Column('notes', sa.String(length=500)),
            sa.Column('total_cost', sa.Numeric(16, 4), nullable=False,
                      server_default='0'),
            sa.Column('created_by', sa.Integer(), sa.ForeignKey('users.id')),
            sa.Column('posted_at', sa.DateTime(timezone=True)),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        )
    _ensure_index('shop_stock_intakes',
                  'ix_shop_stock_intakes_intake_number', ['intake_number'],
                  unique=True)
    _ensure_index('shop_stock_intakes',
                  'ix_shop_stock_intakes_branch_id', ['branch_id'])
    _ensure_index('shop_stock_intakes',
                  'ix_shop_stock_intakes_status', ['status'])

    if not _has_table('shop_stock_intake_items'):
        op.create_table(
            'shop_stock_intake_items',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('intake_id', sa.Integer(),
                      sa.ForeignKey('shop_stock_intakes.id'), nullable=False),
            sa.Column('product_id', sa.Integer(),
                      sa.ForeignKey('shop_products.id'), nullable=False),
            sa.Column('variant_id', sa.Integer(),
                      sa.ForeignKey('shop_product_variants.id')),
            sa.Column('quantity', sa.Integer(), nullable=False,
                      server_default='0'),
            sa.Column('unit_cost', sa.Numeric(16, 4), nullable=False,
                      server_default='0'),
            sa.Column('barcode', sa.String(length=64)),
            sa.Column('note', sa.String(length=255)),
        )
    _ensure_index('shop_stock_intake_items',
                  'ix_shop_stock_intake_items_intake_id', ['intake_id'])
    _ensure_index('shop_stock_intake_items',
                  'ix_shop_stock_intake_items_product_id', ['product_id'])
    _ensure_index('shop_stock_intake_items',
                  'ix_shop_stock_intake_items_variant_id', ['variant_id'])
    _ensure_index('shop_stock_intake_items',
                  'ix_shop_stock_intake_items_barcode', ['barcode'])


def downgrade():
    op.drop_table('shop_stock_intake_items')
    op.drop_table('shop_stock_intakes')
    op.drop_table('shop_barcode_identifiers')
