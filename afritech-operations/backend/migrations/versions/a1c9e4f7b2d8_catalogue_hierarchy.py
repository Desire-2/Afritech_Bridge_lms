"""catalogue hierarchy: product types and device models

Adds the two identity levels the search-first catalogue flow needs between a
category and a brand:

* ``shop_product_types`` — what kind of thing a product is (charger, cover,
  handset). A type may be narrowed to one category.
* ``shop_device_models`` — a model owned by one brand (Tecno → Pop 8). The
  ``(brand, model)`` pair is the identity; names are not globally unique.

``shop_products`` gains ``product_type_id`` and ``device_model_id``. No
existing row is rewritten and neither column is required, so historical
catalogue data keeps working exactly as before.

Fresh installations are a special case: revision ``c7f3a9d21b45`` bootstraps
every ``shop_*`` table from SQLAlchemy metadata, so a from-scratch upgrade
already has the new tables and columns by the time this revision runs. Every
step checks the inspector first.

Revision ID: a1c9e4f7b2d8
Revises: b8e4c1f92d30
Create Date: 2026-12-03
"""
from alembic import op
import sqlalchemy as sa

revision = 'a1c9e4f7b2d8'
down_revision = 'b8e4c1f92d30'
branch = None


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(name):
    return name in _inspector().get_table_names()


def _has_column(table, name):
    if not _has_table(table):
        return False
    return name in {column['name'] for column in
                    _inspector().get_columns(table)}


def _ensure_index(table, name, columns, unique=False):
    existing = {index['name'] for index in _inspector().get_indexes(table)}
    if name not in existing:
        op.create_index(name, table, columns, unique=unique)


def upgrade():
    if not _has_table('shop_product_types'):
        op.create_table(
            'shop_product_types',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('name', sa.String(length=128), nullable=False),
            sa.Column('code', sa.String(length=64), nullable=False),
            sa.Column('category_id', sa.Integer(),
                      sa.ForeignKey('shop_product_categories.id')),
            sa.Column('description', sa.String(length=500)),
            sa.Column('is_active', sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True),
                      nullable=False),
        )
    _ensure_index('shop_product_types', 'ix_shop_product_types_id', ['id'])
    _ensure_index('shop_product_types', 'ix_shop_product_types_name', ['name'])
    _ensure_index('shop_product_types', 'ix_shop_product_types_code',
                  ['code'], unique=True)
    _ensure_index('shop_product_types',
                  'ix_shop_product_types_category_id', ['category_id'])

    if not _has_table('shop_device_models'):
        op.create_table(
            'shop_device_models',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('brand_id', sa.Integer(),
                      sa.ForeignKey('shop_brands.id'), nullable=False),
            sa.Column('name', sa.String(length=128), nullable=False),
            sa.Column('code', sa.String(length=64), nullable=False),
            sa.Column('is_active', sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column('created_at', sa.DateTime(timezone=True),
                      nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True),
                      nullable=False),
            sa.UniqueConstraint('brand_id', 'name',
                                name='uq_shop_device_model_brand_name'),
        )
    _ensure_index('shop_device_models', 'ix_shop_device_models_id', ['id'])
    _ensure_index('shop_device_models', 'ix_shop_device_models_name', ['name'])
    _ensure_index('shop_device_models', 'ix_shop_device_models_code',
                  ['code'], unique=True)
    _ensure_index('shop_device_models', 'ix_shop_device_models_brand_id',
                  ['brand_id'])

    # SQLite accepts a nullable REFERENCES column added by ALTER TABLE, but not
    # a constraint attached to an existing table; Alembic's generic path would
    # emit ALTER TABLE ADD CONSTRAINT and fail. Use SQLite's own syntax there
    # and the regular path everywhere else.
    missing = [column for column in ('product_type_id', 'device_model_id')
               if not _has_column('shop_products', column)]
    if missing:
        if op.get_bind().dialect.name == 'sqlite':
            references = {
                'product_type_id': 'shop_product_types',
                'device_model_id': 'shop_device_models',
            }
            for column in missing:
                op.execute(
                    f'ALTER TABLE shop_products ADD COLUMN {column} INTEGER '
                    f'REFERENCES {references[column]} (id)')
        else:
            if 'product_type_id' in missing:
                op.add_column('shop_products', sa.Column(
                    'product_type_id', sa.Integer(),
                    sa.ForeignKey('shop_product_types.id'), nullable=True))
            if 'device_model_id' in missing:
                op.add_column('shop_products', sa.Column(
                    'device_model_id', sa.Integer(),
                    sa.ForeignKey('shop_device_models.id'), nullable=True))
    _ensure_index('shop_products', 'ix_shop_products_product_type_id',
                  ['product_type_id'])
    _ensure_index('shop_products', 'ix_shop_products_device_model_id',
                  ['device_model_id'])


def downgrade():
    # SQLite refuses to drop a column that an index or foreign key still
    # references, and it cannot drop a foreign key on its own. Remove the
    # indexes first, then rebuild the table in batch mode without the two
    # columns (batch mode is a no-op cost on servers that support ALTER).
    product_indexes = {index['name'] for index in
                       _inspector().get_indexes('shop_products')}
    for name in ('ix_shop_products_device_model_id',
                 'ix_shop_products_product_type_id'):
        if name in product_indexes:
            op.drop_index(name, table_name='shop_products')

    removable = [column for column in ('device_model_id', 'product_type_id')
                 if _has_column('shop_products', column)]
    if removable:
        with op.batch_alter_table('shop_products') as batch:
            for column in removable:
                batch.drop_column(column)

    if _has_table('shop_device_models'):
        op.drop_table('shop_device_models')
    if _has_table('shop_product_types'):
        op.drop_table('shop_product_types')
