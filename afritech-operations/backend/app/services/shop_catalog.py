"""Catalogue identity helpers shared by product forms and stock intake.

The shop hierarchy is deliberately explicit:

``category → product type → brand → device model → product → variation``

This module is the one place that decides whether two typed names mean the
same catalogue record. Comparisons collapse case and repeated whitespace, but
they never fuzzy-match unrelated names — a possible duplicate is surfaced to
the caller so an operator can choose the existing record.
"""
import re

from ..extensions import db
from ..models import (
    ShopBrand, ShopDeviceModel, ShopProduct, ShopProductCategory,
    ShopProductType, ShopProductVariant,
)
from .shop_inventory import ShopStockError
from .shop_sku import consume_reservation, reserve_sku


def normalize_label(value) -> str:
    """Canonical comparison form for a human-entered catalogue label."""
    return re.sub(r'\s+', ' ', str(value or '').strip()).casefold()


def make_code(prefix: str, name: str, model) -> str:
    """Return a unique, human-readable code for a catalogue record."""
    stem = re.sub(r'[^A-Z0-9]+', '-', str(name or '').strip().upper()).strip('-')
    stem = stem[:48] or 'ITEM'
    base = f'{prefix}-{stem}'
    candidate = base
    suffix = 2
    while model.query.filter_by(code=candidate).first() is not None:
        candidate = f'{base}-{suffix}'
        suffix += 1
    return candidate


def find_brand(name):
    wanted = normalize_label(name)
    if not wanted:
        return None
    return next((row for row in ShopBrand.query.order_by(ShopBrand.id).all()
                 if normalize_label(row.name) == wanted), None)


def find_product_type(name, category_id=None):
    wanted = normalize_label(name)
    if not wanted:
        return None
    rows = ShopProductType.query
    if category_id not in (None, ''):
        rows = rows.filter_by(category_id=int(category_id))
    return next((row for row in rows.order_by(ShopProductType.id).all()
                 if normalize_label(row.name) == wanted), None)


def find_device_model(brand_id, name):
    wanted = normalize_label(name)
    if not wanted or brand_id in (None, ''):
        return None
    return next((row for row in ShopDeviceModel.query.filter_by(
        brand_id=int(brand_id)).order_by(ShopDeviceModel.id).all()
        if normalize_label(row.name) == wanted), None)


def find_product_by_hierarchy(*, category_id=None, product_type_id=None,
                              brand_id=None, device_model_id=None):
    """The one product a hierarchy points at, or ``None``.

    A partially filled hierarchy is not enough to reuse a row automatically —
    we require the product type and device model (the two identity-bearing
    levels) before guessing.
    """
    if not product_type_id or not device_model_id:
        return None
    query = ShopProduct.query.filter_by(
        product_type_id=int(product_type_id),
        device_model_id=int(device_model_id),
        brand_id=int(brand_id) if brand_id else None,
    )
    if category_id not in (None, ''):
        query = query.filter_by(category_id=int(category_id))
    return query.filter(ShopProduct.status != 'archived').order_by(
        ShopProduct.id).first()


def variant_identity(name, attributes=None) -> str:
    """Stable identity from the meaningful variation attributes.

    Attribute values win over the display name because "Gold" and "gold "
    describe the same variation even when an operator typed the label
    differently. A variation without attributes falls back to its name.
    """
    if isinstance(attributes, dict):
        pairs = sorted(
            (normalize_label(key), normalize_label(value))
            for key, value in attributes.items()
            if normalize_label(key) and normalize_label(value)
        )
        if pairs:
            return '|'.join(f'{key}={value}' for key, value in pairs)
    return normalize_label(name)


def find_variant(product, name, attributes=None):
    wanted = variant_identity(name, attributes)
    if not wanted:
        return None
    for variant in product.variants:
        if not variant.is_active:
            continue
        if variant_identity(variant.name, variant.attributes) == wanted:
            return variant
    return None


def next_variant_sku(product) -> str:
    """Next ``{product}-{n}`` SKU that is not already used anywhere."""
    index = len(product.variants) + 1
    while True:
        candidate = f'{product.sku}-{index}'
        taken = (ShopProductVariant.query.filter_by(sku=candidate).first()
                 or ShopProduct.query.filter_by(sku=candidate).first())
        if taken is None:
            return candidate
        index += 1


def product_display_name(*, brand=None, model=None, product_type=None,
                         fallback=None):
    parts = [getattr(brand, 'name', None), getattr(model, 'name', None),
             getattr(product_type, 'name', None)]
    name = ' '.join(part for part in parts if part).strip()
    return name or (str(fallback).strip() if fallback else 'Shop product')


def resolve_hierarchy(data, *, existing=None):
    """Validate and return ``(category, product_type, brand, model)``.

    A device model belongs to exactly one brand, and a product type belongs to
    exactly one category. Rejecting a mismatched pair early stops a Tecno cover
    from quietly becoming an Infinix model or a charger type.
    """
    def object_for(model, key):
        value = data.get(key, getattr(existing, key, None) if existing else None)
        if value in (None, ''):
            return None
        try:
            row = model.query.get(int(value))
        except (TypeError, ValueError):
            raise ShopStockError(f'Invalid {key}', 400, 'invalid_hierarchy')
        if row is None:
            raise ShopStockError(f'{key.replace("_", " ").title()} not found',
                                 404, 'not_found')
        return row

    category = object_for(ShopProductCategory, 'category_id')
    product_type = object_for(ShopProductType, 'product_type_id')
    brand = object_for(ShopBrand, 'brand_id')
    model = object_for(ShopDeviceModel, 'device_model_id')
    if model is not None and brand is not None and model.brand_id != brand.id:
        raise ShopStockError(
            f'{model.name} belongs to {model.brand.name}, not {brand.name}.',
            400, 'model_brand_mismatch')
    if (product_type is not None and category is not None
            and product_type.category_id is not None
            and product_type.category_id != category.id):
        raise ShopStockError(
            f'{product_type.name} is not in the {category.name} category.',
            400, 'type_category_mismatch')
    return category, product_type, brand, model


def create_catalogue_product(data, *, user_id=None, allow_shared_barcode=False):
    """Create one product plus its first variation inside the caller's txn.

    The guided intake uses this to receive a model that is not in the
    catalogue yet: the same hierarchy rules, SKU allocation and barcode
    registry as the product form, without duplicating the route logic. The
    caller commits (or rolls back) the surrounding transaction.
    """
    from .barcode import register_generated_barcode, validate_barcode

    name = str(data.get('name') or '').strip()
    if not name:
        raise ShopStockError('Product name is required', 400, 'name_required')
    category, product_type, brand, model = resolve_hierarchy(data)
    if not product_type or not model:
        raise ShopStockError(
            'A new bulk-received product needs a product type and device model',
            400, 'hierarchy_required')
    duplicate = find_product_by_hierarchy(
        category_id=category.id if category else None,
        product_type_id=product_type.id, brand_id=brand.id,
        device_model_id=model.id)
    if duplicate is not None and not data.get('allow_duplicate_product'):
        raise ShopStockError(
            f'{duplicate.name} already exists for {brand.name} {model.name}.',
            409, 'duplicate_product')

    barcode = data.get('barcode')
    if barcode not in (None, ''):
        barcode = validate_barcode(barcode, data.get('barcode_format'))
        clash = (ShopProduct.query.filter_by(barcode=barcode).first()
                 or ShopProductVariant.query.filter_by(barcode=barcode).first())
        if clash is not None and not allow_shared_barcode:
            raise ShopStockError('This barcode is already assigned to another '
                                 'product.', 409, 'duplicate_barcode')
    try:
        sku, _reserved = reserve_sku(barcode, user_id=user_id)
    except Exception as error:  # ShopSkuError without a route-level import
        raise ShopStockError(str(error), 500, 'sku_generator_failed') from error

    product = ShopProduct(
        sku=sku, name=name,
        description=data.get('description'),
        category_id=category.id if category else None,
        product_type_id=product_type.id,
        brand_id=brand.id,
        device_model_id=model.id,
        supplier_id=data.get('supplier_id'),
        unit=data.get('unit') or 'pcs',
        purchase_cost=data.get('purchase_cost') or 0,
        selling_price=data.get('selling_price') or 0,
        min_selling_price=data.get('min_selling_price'),
        min_stock_level=int(data.get('min_stock_level') or 0),
        reorder_level=int(data.get('reorder_level') or 0),
        reorder_quantity=int(data.get('reorder_quantity') or 0),
        status=data.get('status') or 'active',
        is_serialized=bool(data.get('is_serialized', False)),
        warranty_months=int(data.get('warranty_months') or 0),
        created_by=user_id,
    )
    if barcode not in (None, ''):
        from .barcode import barcode_identity
        fmt, btype = barcode_identity(barcode, data.get('barcode_format'),
                                      data.get('barcode_type'))
        product.barcode, product.barcode_format, product.barcode_type = (
            barcode, fmt, btype)
    db.session.add(product)
    db.session.flush()
    if not product.barcode:
        register_generated_barcode(product, is_product=True, created_by=user_id)
    consume_reservation(sku, product.barcode, user_id=user_id)

    variant_data = data.get('variant') if isinstance(data.get('variant'), dict) else None
    variant_name = ((variant_data or {}).get('name') or data.get('variant_name')
                    or 'Standard')
    variant = ShopProductVariant(
        product_id=product.id, sku=f'{product.sku}-1', name=variant_name,
        attributes=(variant_data or {}).get('attributes') or data.get('attributes') or {},
    )
    supplied = ((variant_data or {}).get('selling_price', data.get('selling_price')))
    if supplied in (None, ''):
        raise ShopStockError(
            f'Variation {variant_name} needs its own selling price', 400,
            'selling_price_required')
    variant.selling_price = float(supplied)
    variant.purchase_cost = ((variant_data or {}).get('purchase_cost')
                             or data.get('purchase_cost') or 0)
    db.session.add(variant)
    db.session.flush()
    if not variant.barcode:
        register_generated_barcode(variant, is_product=False, created_by=user_id)
    return product, variant

