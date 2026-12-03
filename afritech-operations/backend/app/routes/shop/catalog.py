"""Shop catalogue: categories, brands, attributes, products, variants, prices.

Catalogue writes never touch stock — stock only ever moves through the
inventory engine when goods are received, sold, transferred or adjusted. Price
and cost edits append a :class:`ShopProductPriceHistory` row so a receipt
printed last month still shows what was charged then.
"""
from datetime import datetime, timezone

from flask import Blueprint, request, jsonify

from ...extensions import db
from ...models import (
    ShopProductCategory, ShopBrand, ShopAttribute, ShopProduct,
    ShopProductVariant, ShopProductAttributeValue, ShopProductPriceHistory,
    ShopBundleItem, SHOP_PRODUCT_STATUSES, Branch, ShopInventoryBalance,
)
from ...auth.auth import require_permission, require_any_permission, current_user
from ...auth.shop_scope import can_view_shop_costs
from ...services.audit import audit
from ..helpers import json_error, parse_json, paginate, paginate_response, required
from .common import (
    payload_for, resolve_variant, request_branch_id_from_body, stock_error,
    current_user_id, notify_shop, user_branch_id,
)
from ...services.shop_inventory import ShopStockError, product_stock, ensure_product
from ...services.shop_sku import (
    SKU_PREFIX, ShopSkuError, consume_reservation, reserve_sku,
)
from ...services.barcode import (
    ShopBarcodeError, UNKNOWN_CONTEXTS, barcode_candidates, barcode_identity,
    barcode_in_use, detect_format, normalize_barcode, record_unknown_scan,
    register_barcode, register_generated_barcode, resolve_all as resolve_all_barcodes,
    sync_generated_registration, validate_barcode,
)

bp = Blueprint('shop_catalog', __name__, url_prefix='/api/shop')


# ── categories ───────────────────────────────────────────────────────────────

@bp.get('/categories')
@require_any_permission('shop.products.view', 'shop.view')
def list_categories():
    rows = ShopProductCategory.query.order_by(
        ShopProductCategory.sort_order, ShopProductCategory.name).all()
    return jsonify({'items': [c.to_dict(include_children=True) for c in rows]})


@bp.post('/categories')
@require_permission('shop.products.create')
def create_category():
    data = parse_json()
    missing = required(data, 'name', 'code')
    if missing:
        return json_error(f'{", ".join(missing)} is required', 400)
    if ShopProductCategory.query.filter_by(code=data['code']).first():
        return json_error('A category with that code already exists', 409)
    row = ShopProductCategory(
        name=data['name'], code=data['code'],
        parent_id=data.get('parent_id'), description=data.get('description'),
        sort_order=int(data.get('sort_order') or 0),
        is_active=bool(data.get('is_active', True)),
    )
    db.session.add(row)
    db.session.commit()
    audit('shop_category_created', 'shop_category', row.id, new_value=row.to_dict())
    return jsonify({'category': row.to_dict(include_children=True)}), 201


@bp.patch('/categories/<int:row_id>')
@require_permission('shop.products.edit')
def update_category(row_id):
    row = ShopProductCategory.query.get(row_id)
    if not row:
        return json_error('Category not found', 404)
    data = parse_json()
    previous = row.to_dict()
    if data.get('name'):
        row.name = data['name']
    if data.get('code') and data['code'] != row.code:
        if ShopProductCategory.query.filter(
                ShopProductCategory.code == data['code'],
                ShopProductCategory.id != row.id).first():
            return json_error('A category with that code already exists', 409)
        row.code = data['code']
    if 'parent_id' in data:
        row.parent_id = data.get('parent_id')
    if 'description' in data:
        row.description = data.get('description')
    if 'sort_order' in data:
        row.sort_order = int(data.get('sort_order') or 0)
    if 'is_active' in data:
        row.is_active = bool(data['is_active'])
    db.session.commit()
    audit('shop_category_updated', 'shop_category', row.id,
          previous_value=previous, new_value=row.to_dict())
    return jsonify({'category': row.to_dict(include_children=True)})


@bp.delete('/categories/<int:row_id>')
@require_permission('shop.products.edit')
def delete_category(row_id):
    """Deactivate a category (soft delete).

    Products keep their ``category_id`` so history, reports and old receipts
    stay intact — the category simply disappears from the pickers.
    """
    row = ShopProductCategory.query.get(row_id)
    if not row:
        return json_error('Category not found', 404)
    previous = row.to_dict()
    row.is_active = False
    affected = ShopProduct.query.filter_by(category_id=row.id).count()
    db.session.commit()
    audit('shop_category_deactivated', 'shop_category', row.id,
          previous_value=previous, new_value=row.to_dict())
    return jsonify({'category': row.to_dict(include_children=True),
                    'affected_products': affected})


# ── brands ───────────────────────────────────────────────────────────────────

@bp.get('/brands')
@require_any_permission('shop.products.view', 'shop.view')
def list_brands():
    rows = ShopBrand.query.order_by(ShopBrand.name).all()
    return jsonify({'items': [b.to_dict() for b in rows]})


@bp.post('/brands')
@require_permission('shop.products.create')
def create_brand():
    data = parse_json()
    missing = required(data, 'name', 'code')
    if missing:
        return json_error(f'{", ".join(missing)} is required', 400)
    if ShopBrand.query.filter_by(code=data['code']).first():
        return json_error('A brand with that code already exists', 409)
    row = ShopBrand(name=data['name'], code=data['code'],
                    is_active=bool(data.get('is_active', True)))
    db.session.add(row)
    db.session.commit()
    audit('shop_brand_created', 'shop_brand', row.id, new_value=row.to_dict())
    return jsonify({'brand': row.to_dict()}), 201


@bp.patch('/brands/<int:row_id>')
@require_permission('shop.products.edit')
def update_brand(row_id):
    row = ShopBrand.query.get(row_id)
    if not row:
        return json_error('Brand not found', 404)
    data = parse_json()
    previous = row.to_dict()
    if data.get('name'):
        row.name = data['name']
    if data.get('code') and data['code'] != row.code:
        if ShopBrand.query.filter(
                ShopBrand.code == data['code'],
                ShopBrand.id != row.id).first():
            return json_error('A brand with that code already exists', 409)
        row.code = data['code']
    if 'is_active' in data:
        row.is_active = bool(data['is_active'])
    db.session.commit()
    audit('shop_brand_updated', 'shop_brand', row.id,
          previous_value=previous, new_value=row.to_dict())
    return jsonify({'brand': row.to_dict()})


@bp.delete('/brands/<int:row_id>')
@require_permission('shop.products.edit')
def delete_brand(row_id):
    """Deactivate a brand (soft delete) — products keep their FK."""
    row = ShopBrand.query.get(row_id)
    if not row:
        return json_error('Brand not found', 404)
    previous = row.to_dict()
    row.is_active = False
    affected = ShopProduct.query.filter_by(brand_id=row.id).count()
    db.session.commit()
    audit('shop_brand_deactivated', 'shop_brand', row.id,
          previous_value=previous, new_value=row.to_dict())
    return jsonify({'brand': row.to_dict(), 'affected_products': affected})


# ── attributes ───────────────────────────────────────────────────────────────

@bp.get('/attributes')
@require_any_permission('shop.products.view', 'shop.view')
def list_attributes():
    rows = ShopAttribute.query.order_by(ShopAttribute.name).all()
    return jsonify({'items': [a.to_dict() for a in rows]})


@bp.post('/attributes')
@require_permission('shop.products.create')
def create_attribute():
    data = parse_json()
    missing = required(data, 'name', 'code')
    if missing:
        return json_error(f'{", ".join(missing)} is required', 400)
    if ShopAttribute.query.filter_by(code=data['code']).first():
        return json_error('An attribute with that code already exists', 409)
    row = ShopAttribute(name=data['name'], code=data['code'],
                        is_active=bool(data.get('is_active', True)))
    db.session.add(row)
    db.session.commit()
    audit('shop_attribute_created', 'shop_attribute', row.id, new_value=row.to_dict())
    return jsonify({'attribute': row.to_dict()}), 201


@bp.patch('/attributes/<int:row_id>')
@require_permission('shop.products.edit')
def update_attribute(row_id):
    row = ShopAttribute.query.get(row_id)
    if not row:
        return json_error('Attribute not found', 404)
    data = parse_json()
    previous = row.to_dict()
    if data.get('name'):
        row.name = data['name']
    if data.get('code') and data['code'] != row.code:
        if ShopAttribute.query.filter(
                ShopAttribute.code == data['code'],
                ShopAttribute.id != row.id).first():
            return json_error('An attribute with that code already exists', 409)
        row.code = data['code']
    if 'is_active' in data:
        row.is_active = bool(data['is_active'])
    db.session.commit()
    audit('shop_attribute_updated', 'shop_attribute', row.id,
          previous_value=previous, new_value=row.to_dict())
    return jsonify({'attribute': row.to_dict()})


@bp.delete('/attributes/<int:row_id>')
@require_permission('shop.products.edit')
def delete_attribute(row_id):
    """Deactivate an attribute (soft delete).

    Attribute values assigned to products are kept — deactivating only
    removes the attribute from future product forms.
    """
    row = ShopAttribute.query.get(row_id)
    if not row:
        return json_error('Attribute not found', 404)
    previous = row.to_dict()
    row.is_active = False
    used = ShopProductAttributeValue.query.filter_by(attribute_id=row.id).count()
    db.session.commit()
    audit('shop_attribute_deactivated', 'shop_attribute', row.id,
          previous_value=previous, new_value=row.to_dict())
    return jsonify({'attribute': row.to_dict(), 'used_values': used})


def _attribute_for(key):
    """Resolve an attribute by id, code or name — creating it when needed."""
    key = str(key).strip()
    if key.isdigit():
        row = ShopAttribute.query.get(int(key))
        if row:
            return row
    row = ShopAttribute.query.filter(
        (ShopAttribute.code == key) | (ShopAttribute.name == key)).first()
    if row:
        return row
    slug = ''.join(ch if ch.isalnum() else '_' for ch in key.lower()).strip('_')
    if ShopAttribute.query.filter_by(code=slug).first():
        slug = f'{slug}_{datetime.now(timezone.utc).strftime("%H%M%S%f")}'
    row = ShopAttribute(name=key, code=slug[:64])
    db.session.add(row)
    db.session.flush()
    return row


# ── products ─────────────────────────────────────────────────────────────────

def _apply_product_attributes(product, entries):
    """Replace the product's attribute values from a payload.

    Accepts a list of ``{attribute_id|attribute_code|name, value}`` or a plain
    ``{code: value}`` mapping.
    """
    if entries is None:
        return
    pairs = []
    if isinstance(entries, dict):
        items = [{'attribute_code': k, 'value': v} for k, v in entries.items()]
    elif isinstance(entries, list):
        items = entries
    else:
        raise ShopStockError('attributes must be a list or object', 400,
                             'invalid_attributes')
    for item in items:
        if not isinstance(item, dict):
            continue
        value = item.get('value')
        if value in (None, ''):
            continue
        key = (item.get('attribute_id') or item.get('attribute_code')
               or item.get('code') or item.get('name'))
        if key in (None, ''):
            continue
        attribute = _attribute_for(key)
        pairs.append((attribute.id, str(value)[:160]))
    product.attribute_values.clear()
    db.session.flush()
    for attribute_id, value in pairs:
        product.attribute_values.append(
            ShopProductAttributeValue(attribute_id=attribute_id, value=value))


def _apply_variants(product, entries, allow_shared=False):
    """Reconcile the product's variants against the payload.

    Entries are matched by SKU: existing rows are updated, new ones are
    created, and variants left out of the payload are retired
    (``is_active=False``) instead of deleted — a retired variant may still
    carry years of sales history and stock movements.
    """
    if entries is None:
        return
    if not isinstance(entries, list):
        raise ShopStockError('variants must be a list', 400, 'invalid_variants')
    seen = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        name = (entry.get('name') or '').strip()
        if not name:
            raise ShopStockError(f'Variant {index + 1} needs a name', 400,
                                 'invalid_variant')
        supplied_sku = (entry.get('sku') or '').strip()
        if supplied_sku:
            # A SKU typed into the form has to obey the same ATB rule as the
            # product's own. Variants the client leaves blank fall through to
            # the derived ``{parent}-{n}`` value below, which already starts
            # with ATB whenever the parent does.
            problem = _sku_format_error(supplied_sku)
            if problem:
                raise ShopStockError(problem, 400, 'invalid_sku')
            sku = supplied_sku
        else:
            sku = f'{product.sku}-{index + 1}'
        clash, _kind = _sku_clash(sku, exclude_product_id=product.id)
        if clash is not None or sku in seen:
            raise ShopStockError(f'Variant SKU {sku} is already in use', 409,
                                 'duplicate_sku')
        seen.add(sku)
        variant = ShopProductVariant.query.filter_by(
            product_id=product.id, sku=sku).first()
        is_new_variant = variant is None
        if variant is None:
            variant = ShopProductVariant(product_id=product.id, sku=sku)
            db.session.add(variant)
        variant.name = name
        variant.attributes = entry.get('attributes') or variant.attributes or {}
        if 'selling_price' in entry:
            variant.selling_price = entry.get('selling_price')
        if 'purchase_cost' in entry:
            variant.purchase_cost = entry.get('purchase_cost')
        if {'barcode', 'barcode_format', 'barcode_type'} & set(entry):
            _apply_barcode_payload(variant, entry, is_product=False,
                                   allow_shared=allow_shared)
        # Every *new* sellable variation gets its own generated barcode. An
        # existing row with no code is left alone unless the caller explicitly
        # opts in, so historical catalogue data is never rewritten silently.
        if (not variant.barcode and 'barcode' not in entry
                and (is_new_variant or entry.get('auto_barcode'))):
            db.session.flush()
            register_generated_barcode(variant, is_product=False,
                                       created_by=current_user_id())
        variant.is_active = bool(entry.get('is_active', True))
        variant.sort_order = int(entry.get('sort_order') or index)
        if 'image_path' in entry:
            variant.image_path = entry.get('image_path')
    for existing in product.variants:
        if existing.sku not in seen:
            existing.is_active = False


def _apply_bundle(product, entries):
    if entries is None:
        return
    if not isinstance(entries, list):
        raise ShopStockError('bundle_items must be a list', 400, 'invalid_bundle')
    product.bundle_items.clear()
    db.session.flush()
    for entry in entries:
        component, _ = resolve_variant({
            'product_id': entry.get('component_product_id') or entry.get('product_id'),
            'sku': entry.get('component_sku') or entry.get('sku'),
            'variant_id': entry.get('component_variant_id'),
        })
        if component.id == product.id:
            raise ShopStockError('A bundle cannot contain itself', 400,
                                 'invalid_bundle')
        quantity = int(entry.get('quantity') or 1)
        if quantity <= 0:
            raise ShopStockError('Bundle quantity must be positive', 400,
                                 'invalid_bundle')
        product.bundle_items.append(
            ShopBundleItem(component_product_id=component.id,
                           component_variant_id=entry.get('component_variant_id'),
                           quantity=quantity))


def _record_price_history(product, field, old, new, reason, variant_id=None):
    if old is None and new is None:
        return
    if old is not None and new is not None and str(old) == str(new):
        return
    db.session.add(ShopProductPriceHistory(
        product_id=product.id, variant_id=variant_id, field=field,
        old_value=None if old is None else str(old),
        new_value=None if new is None else str(new),
        reason=reason, changed_by=current_user_id(),
        created_at=datetime.now(timezone.utc),
    ))


# ── barcodes ─────────────────────────────────────────────────────────────────

def _normalize_incoming_barcode(value, fmt=None):
    """Normalize a barcode from a payload; ``None``/``''`` means "clear"."""
    if value in (None, ''):
        return None
    return validate_barcode(value, fmt)


def _barcode_from_payload(data):
    """``(barcode, barcode_format, barcode_type)`` for a create body."""
    normalized = _normalize_incoming_barcode(data.get('barcode'),
                                             data.get('barcode_format'))
    if normalized is None:
        return None, None, data.get('barcode_type') or 'external'
    fmt, btype = barcode_identity(normalized, data.get('barcode_format'),
                                  data.get('barcode_type'))
    return normalized, fmt, btype


def _stock_error(error):
    """Answer for a rejected payload, undoing partial writes first.

    Handles any :class:`ShopStockError` — the barcode subclass carries an
    ``existing`` row *and* every ``candidates`` owner of a shared code, the
    plain variant/bundle errors do not.
    """
    db.session.rollback()
    payload = {'error': error.message, 'code': error.code}
    existing = getattr(error, 'existing', None)
    if existing:
        payload['existing'] = existing
    candidates = getattr(error, 'candidates', None)
    if candidates:
        payload['candidates'] = candidates
    return jsonify(payload), error.status


def _barcode_error(error):
    """Backwards-compatible name for the barcode-flavoured case."""
    return _stock_error(error)


def _forced_barcode_change(data):
    """True only for the deliberate, audited super-admin correction path."""
    user = current_user()
    return bool(data.get('force_barcode_change') and user
                and getattr(user, 'is_super_admin', False))


def _apply_barcode_payload(row, data, *, is_product, allow_shared=False):
    """Validate the barcode fields of a payload and write them onto a product
    or variant.

    Raises :class:`ShopBarcodeError` — including the 409 that names every row
    already carrying the code — so callers answer with :func:`_barcode_error`.
    ``allow_shared`` (or ``allow_shared_barcode`` in the payload) takes a code
    another product already owns on purpose; a code owned *inside this same
    product* is never shareable.
    """
    previous_code = row.barcode
    if 'barcode' in data:
        barcode = _normalize_incoming_barcode(data.get('barcode'),
                                              data.get('barcode_format'))
    else:
        barcode = row.barcode
    fmt = data['barcode_format'] if 'barcode_format' in data else None
    btype = data['barcode_type'] if 'barcode_type' in data else None
    if barcode:
        if fmt:
            barcode = validate_barcode(barcode, fmt)
        if (row.id and row.barcode and row.barcode != barcode
                and barcode_in_use(row if is_product else row.product,
                                   None if is_product else row)
                and not _forced_barcode_change(data)):
            raise ShopBarcodeError(
                'This barcode is locked because the item has already moved '
                'stock or been sold. A super admin can force a controlled '
                'correction with force_barcode_change and a reason.', 409,
                'barcode_locked')
        conflict = _duplicate_barcode_error(
            barcode_candidates(
                barcode,
                exclude_product_id=row.id if is_product else None,
                exclude_variant_id=None if is_product else row.id),
            own_tree_ids={row.id if is_product else row.product_id},
            allow_shared=allow_shared or bool(data.get('allow_shared_barcode')))
        if conflict is not None:
            raise conflict
        if fmt is None and row.barcode == barcode:
            fmt = row.barcode_format
        fmt, btype = barcode_identity(barcode, fmt, btype)
    else:
        fmt, btype = None, btype or 'external'
    row.barcode = barcode
    row.barcode_format = fmt
    row.barcode_type = btype
    # A controlled correction or a clear has to move the registry with the
    # column; otherwise a retired code could be minted again and the new code
    # would live outside the DB-level uniqueness guarantee.
    if row.id:
        sync_generated_registration(
            row, is_product=is_product, previous_code=previous_code,
            created_by=current_user_id())


def _duplicate_barcode_error(candidates, *, own_tree_ids=(), allow_shared=False):
    """The 409 for a code somebody already carries, or ``None`` when free.

    One printed EAN-13 can legitimately sit on several rebranded rows, so a
    cross-product collision is only refused until the caller states
    ``allow_shared_barcode`` — and then reports every owner in ``candidates``
    so the form can show them. A collision *inside one product tree* (a
    variant shadowing its parent, a product taking its variant's code) is
    always refused: the till could not disambiguate between rows of a single
    product, and there is nothing to choose between.
    """
    if not candidates:
        return None
    own = [c for c in candidates if c['product_id'] in own_tree_ids]
    if not own and allow_shared:
        return None
    blocking = own or candidates
    return ShopBarcodeError(
        'This barcode is already assigned to another product.', 409,
        'duplicate_barcode', existing=blocking[0], candidates=candidates)


# ── SKU ───────────────────────────────────────────────────────────────────────

def _sku_format_error(sku):
    """``None`` when ``sku`` is acceptable, otherwise the message to return.

    Every SKU the API is *given* has to carry the ``ATB`` prefix: it is the
    shop's internal identifier, not a free-text label. SKUs the backend mints
    itself always satisfy this by construction (see
    :func:`app.services.shop_sku.format_sku`).
    """
    if not sku:
        return 'SKU is required'
    if not sku.startswith(SKU_PREFIX) or len(sku) <= len(SKU_PREFIX):
        return 'SKU must begin with ATB'
    if any(ch.isspace() for ch in sku):
        return 'SKU must not contain spaces'
    if len(sku) > 64:
        return 'SKU must be 64 characters or fewer'
    return None


def _sku_clash(sku, exclude_product_id=None):
    """``(row, kind)`` for whoever already owns ``sku`` — a product or a
    variant.

    ``shop_products.sku`` and ``shop_product_variants.sku`` each carry their
    own unique index, but they are separate namespaces as far as SQLite and
    PostgreSQL are concerned. Only the API can police the pair, and it has
    to: a product that takes a variant's code would leave the till resolving
    one string to two different rows.
    """
    query = ShopProduct.query.filter(ShopProduct.sku == sku)
    if exclude_product_id:
        query = query.filter(ShopProduct.id != exclude_product_id)
    product = query.first()
    if product is not None:
        return product, 'product'

    query = ShopProductVariant.query.filter(ShopProductVariant.sku == sku)
    if exclude_product_id:
        query = query.filter(ShopProductVariant.product_id != exclude_product_id)
    variant = query.first()
    if variant is not None:
        return variant, 'variant'
    return None, None


def _duplicate_sku_error(existing, sku, kind='product'):
    """409 naming the row that already owns ``sku`` — the machine-readable
    twin of ``duplicate_barcode`` so the form can show the product instead of
    a bare sentence."""
    if kind == 'variant':
        parent = ShopProduct.query.get(existing.product_id)
        owner = {
            'kind': 'variant',
            'id': existing.id,
            'name': existing.name,
            'sku': existing.sku,
            'barcode': existing.barcode,
            'status': 'active' if existing.is_active else 'inactive',
            'product_name': parent.name if parent else None,
        }
    else:
        owner = {
            'kind': 'product',
            'id': existing.id,
            'name': existing.name,
            'sku': existing.sku,
            'barcode': existing.barcode,
            'status': existing.status,
            'product_name': None,
        }
    return jsonify({
        'error': f'Product SKU {sku} already exists',
        'code': 'duplicate_sku',
        'existing': owner,
    }), 409


def _resolve_sku(data, barcode):
    """The SKU this create is allowed to store.

    A supplied SKU must already be a valid ``ATB…`` value; an absent one is
    minted here, keyed to ``barcode`` so re-scanning during a retry hands back
    the same number instead of spending another.
    """
    supplied = data.get('sku')
    if supplied not in (None, ''):
        sku = str(supplied).strip()
        problem = _sku_format_error(sku)
        if problem:
            return None, json_error(problem, 400, 'invalid_sku')
        return sku, None
    try:
        sku, _reserved = reserve_sku(barcode, user_id=current_user_id())
    except ShopSkuError as error:
        db.session.rollback()
        return None, json_error(str(error), 500, 'sku_generator_failed')
    return sku, None


def _incoming_barcode(data):
    """Normalized barcode for a payload, or ``None`` when it carries none.

    Runs *before* the SKU is allocated so the reservation can be keyed on the
    code, and before anything is written so an invalid code still answers with
    a clean 400 rather than a half-built row. Raises :class:`ShopBarcodeError`.
    """
    return _normalize_incoming_barcode(data.get('barcode'),
                                       data.get('barcode_format'))


@bp.get('/products')
@require_any_permission('shop.products.view', 'shop.view')
def list_products():
    q = ShopProduct.query
    search = request.args.get('q', '').strip()
    if search:
        like = f'%{search}%'
        q = q.filter(db.or_(
            ShopProduct.name.ilike(like),
            ShopProduct.sku.ilike(like),
            ShopProduct.barcode.ilike(like),
            # A variation is a sellable identity of its own: typing its SKU or
            # scanning its label into the catalogue search must find the parent.
            ShopProduct.variants.any(db.or_(
                ShopProductVariant.name.ilike(like),
                ShopProductVariant.sku.ilike(like),
                ShopProductVariant.barcode.ilike(like),
            )),
        ))
    if request.args.get('category_id', type=int):
        q = q.filter_by(category_id=request.args.get('category_id', type=int))
    if request.args.get('brand_id', type=int):
        q = q.filter_by(brand_id=request.args.get('brand_id', type=int))
    if request.args.get('supplier_id', type=int):
        q = q.filter_by(supplier_id=request.args.get('supplier_id', type=int))
    status = request.args.get('status')
    if status:
        q = q.filter_by(status=status)
    else:
        q = q.filter(ShopProduct.status != 'archived')
    if request.args.get('serialized') == 'true':
        q = q.filter(ShopProduct.is_serialized.is_(True))
    if request.args.get('bundle') == 'true':
        q = q.filter(ShopProduct.is_bundle.is_(True))
    if request.args.get('low_stock') == 'true':
        q = q.filter(ShopProduct.min_stock_level > 0)
    order = request.args.get('order', 'name')
    ordering = {'name': ShopProduct.name,
                'created': ShopProduct.created_at.desc(),
                'price': ShopProduct.selling_price.desc()}.get(order, ShopProduct.name)
    p = paginate(q.order_by(ordering))
    branch_id = request.args.get('branch_id', type=int)
    items = []
    for product in p.items:
        # Always attach stock: branch_id narrows it, None aggregates every
        # branch — the POS needs a usable "available" figure either way.
        items.append(payload_for(product, stock=product_stock(product.id, branch_id)))
    return paginate_response(items, p)


@bp.get('/products/lookup')
@require_any_permission('shop.products.view', 'shop.sales.create', 'shop.view')
def lookup_product():
    """Resolve a scanned barcode or typed SKU for the POS.

    Same contract as ``/products/barcode`` (``code`` alias for ``value``) so
    both entry points record unknown scans and share one code path.
    """
    value = request.args.get('code') or request.args.get('value')
    if not value:
        return json_error('code is required', 400)
    return _lookup_barcode(value)


@bp.get('/products/barcode/<path:value>')
@require_any_permission('shop.products.view', 'shop.sales.create', 'shop.view')
def lookup_barcode(value):
    """Resolve a scanned barcode for POS, receiving and stock counts."""
    return _lookup_barcode(value)


@bp.get('/products/barcode')
@require_any_permission('shop.products.view', 'shop.sales.create', 'shop.view')
def lookup_barcode_query():
    """Same lookup for callers that cannot put the value in the path."""
    value = request.args.get('value') or request.args.get('code')
    if not value:
        return json_error('value is required', 400)
    return _lookup_barcode(value)


def _lookup_barcode(value):
    try:
        code = normalize_barcode(value)
    except ShopBarcodeError as error:
        return _barcode_error(error)
    if not code:
        return json_error('value is required', 400)
    context = request.args.get('context')
    if context and context not in UNKNOWN_CONTEXTS:
        return json_error(
            f'context must be one of {", ".join(UNKNOWN_CONTEXTS)}', 400,
            'invalid_context')
    branch_id = request.args.get('branch_id', type=int)
    if branch_id is None:
        # Availability is branch-specific: default to the caller's own branch
        # so a till never sells stock it does not physically hold.
        branch_id = user_branch_id()
    scanned_format = detect_format(code)
    matches = resolve_all_barcodes(code)
    if not matches:
        _record_unknown_scan(code, context, branch_id)
        return jsonify({
            'found': False,
            'barcode': code,
            'barcode_format': scanned_format,
            'message': 'No product with this barcode exists in the current inventory.',
        })
    if len(matches) > 1:
        # One printed code, several rebranded rows — never guess which one the
        # operator means; hand back every owner (with stock) and let the
        # station choose.
        candidates = []
        for product, variant, matched_by in matches:
            stock = _scan_stock(product, variant, branch_id)
            candidates.append({
                'product': payload_for(product, stock=stock),
                'variant': payload_for(variant) if variant is not None else None,
                'available_stock': stock['available'],
                'match': matched_by,
            })
        return jsonify({
            'found': True,
            'ambiguous': True,
            'match': matches[0][2],
            'barcode': code,
            'barcode_format': scanned_format,
            'branch_id': branch_id,
            'candidates': candidates,
            'message': (f'{len(matches)} products share this barcode — '
                        'choose which one to use.'),
        })
    product, variant, matched_by = matches[0]
    stock = _scan_stock(product, variant, branch_id)
    response = {
        'found': True,
        'ambiguous': False,
        'match': matched_by,
        'barcode': code,
        'barcode_format': scanned_format,
        'product': payload_for(product, stock=stock),
        'variant': payload_for(variant) if variant is not None else None,
        'available_stock': stock['available'],
        'branch_id': branch_id,
    }
    figures = _scan_branch_figures(product, variant, branch_id)
    if figures:
        response['branches'] = figures
    return jsonify(response)


def _scan_stock(product, variant, branch_id):
    """On-hand/available figures for the scanned item at ``branch_id``."""
    if variant is None:
        data = product_stock(product.id, branch_id)
        return {key: data[key]
                for key in ('on_hand', 'reserved', 'damaged', 'available')}
    query = ShopInventoryBalance.query.filter_by(product_id=product.id,
                                                 variant_id=variant.id)
    if branch_id is not None:
        query = query.filter_by(branch_id=branch_id)
    rows = query.all()
    return {
        'on_hand': sum(int(row.quantity) for row in rows),
        'reserved': sum(int(row.reserved_quantity) for row in rows),
        'damaged': sum(int(row.damaged_quantity) for row in rows),
        'available': sum(max(int(row.quantity) - int(row.reserved_quantity), 0)
                         for row in rows),
    }


def _scan_branch_figures(product, variant, branch_id):
    """Availability at the other branches — inventory readers only."""
    user = current_user()
    if user is None or not user.has_permission('shop.inventory.view'):
        return None
    query = ShopInventoryBalance.query.filter_by(product_id=product.id)
    if variant is not None:
        query = query.filter_by(variant_id=variant.id)
    figures = []
    for row in query.all():
        available = max(int(row.quantity) - int(row.reserved_quantity), 0)
        if available <= 0 or row.branch_id == branch_id:
            continue
        figures.append({'branch_id': row.branch_id,
                        'name': row.branch.name if row.branch else None,
                        'available': available})
    return figures or None


def _record_unknown_scan(code, context, branch_id):
    """Queue an unresolved scan — cataloguers are told after the third hit."""
    if not context:
        return None
    user = current_user()
    if user is None:
        return None
    permissions = user.permissions
    allowed = ('*' in permissions or 'shop.sales.create' in permissions
               or any(permission.startswith('shop.inventory.')
                      for permission in permissions))
    if not allowed:
        return None
    if branch_id is None:
        branch_id = user_branch_id()
    if branch_id is None or Branch.query.get(branch_id) is None:
        return None
    return record_unknown_scan(code, context=context, branch_id=branch_id,
                               user_id=user.id)


@bp.post('/products/<int:product_id>/barcode')
@require_permission('shop.products.edit')
def assign_product_barcode(product_id):
    """Register, reassign or clear a barcode on a product or one variant."""
    product = ShopProduct.query.get(product_id)
    if not product:
        return json_error('Product not found', 404)
    data = parse_json()
    if 'barcode' not in data:
        return json_error('barcode is required', 400, 'barcode_required')
    variant = None
    if data.get('variant_id') not in (None, ''):
        try:
            variant_id = int(data['variant_id'])
        except (TypeError, ValueError):
            return json_error('Invalid variant_id', 400, 'invalid_variant')
        variant = ShopProductVariant.query.get(variant_id)
        if variant is None or variant.product_id != product.id:
            return json_error('Variant not found', 404, 'variant_not_found')
    target = variant if variant is not None else product
    if (barcode_in_use(product, variant)
            and (data.get('barcode') or None) != (target.barcode or None)
            and not _forced_barcode_change(data)):
        return json_error(
            'This barcode is locked because the item has already moved stock '
            'or been sold. A super admin can force a controlled correction.',
            409, 'barcode_locked')
    if not data.get('barcode'):
        previous = {'barcode': target.barcode,
                    'barcode_format': target.barcode_format,
                    'barcode_type': target.barcode_type}
        previous_code = target.barcode
        target.barcode = None
        target.barcode_format = None
        target.barcode_type = 'external'
        sync_generated_registration(
            target, is_product=variant is None, previous_code=previous_code,
            created_by=current_user_id())
        db.session.commit()
        if previous['barcode']:
            audit('shop_barcode_changed',
                  'shop_product_variant' if variant is not None else 'shop_product',
                  target.id, previous_value=previous,
                  new_value={'barcode': None, 'barcode_format': None,
                             'barcode_type': 'external'})
        return jsonify(_barcode_assignment_payload(product, variant))
    try:
        previous_code = target.barcode
        register_barcode(current_user(), product=product, value=data['barcode'],
                         fmt=data.get('barcode_format'),
                         btype=data.get('barcode_type'), variant=variant,
                         allow_shared=bool(data.get('allow_shared_barcode')))
        sync_generated_registration(
            target, is_product=variant is None, previous_code=previous_code,
            created_by=current_user_id())
        db.session.commit()
    except ShopBarcodeError as error:
        return _barcode_error(error)
    return jsonify(_barcode_assignment_payload(product, variant))


def _barcode_assignment_payload(product, variant):
    payload = {'product': payload_for(product)}
    if variant is not None:
        payload['variant'] = payload_for(variant)
    return payload


@bp.get('/products/<int:product_id>')
@require_any_permission('shop.products.view', 'shop.view')
def get_product(product_id):
    product = ShopProduct.query.get(product_id)
    if not product:
        return json_error('Product not found', 404)
    data = payload_for(product, stock=product_stock(product.id))
    user = current_user()
    if user.has_permission('shop.products.view'):
        data['variants'] = [payload_for(v) for v in product.variants]
        data['price_history'] = [h.to_dict() for h in product.price_history[:20]] \
            if user.has_permission('shop.pricing.view') else []
    return jsonify({'product': data})


@bp.get('/products/<int:product_id>/price-history')
@require_any_permission('shop.pricing.view', 'shop.pricing.manage')
def product_price_history(product_id):
    """Full cost/price change log for a product, newest first.

    Money data: gated on the pricing scope rather than plain catalogue view,
    and paginated so a long-lived product never ships unbounded history.
    """
    product = ShopProduct.query.get(product_id)
    if not product:
        return json_error('Product not found', 404)
    q = ShopProductPriceHistory.query.filter_by(product_id=product.id)
    variant_id = request.args.get('variant_id', type=int)
    if variant_id:
        q = q.filter_by(variant_id=variant_id)
    p = paginate(q.order_by(ShopProductPriceHistory.created_at.desc(),
                            ShopProductPriceHistory.id.desc()))
    return paginate_response([h.to_dict() for h in p.items], p)


@bp.post('/products/generate-sku')
@require_permission('shop.products.create')
def generate_product_sku_endpoint():
    """Hand out the next ``ATB…`` SKU for a barcode that is not yet a product.

    Called the instant a barcode is scanned on the Add Product form so the
    operator sees the SKU before typing anything else, instead of after they
    submit. Properties that matter:

    * **Idempotent per (barcode, operator).** A browser that times out and
      retries gets the number it was already given rather than spending a
      second one; a colleague preparing a *different* product for the same
      shared code mints their own.
    * **Never mints for a code we already hold — unless shared creation was
      asked for.** An existing owner is reported back (with every other owner
      when the code is shared) so the form can offer View/Edit, or, once the
      operator opts in with ``allow_shared_barcode``, a fresh SKU for a second
      product carrying the same printed code.
    """
    data = parse_json()
    raw = data.get('barcode')
    barcode = None
    if raw not in (None, ''):
        try:
            barcode = normalize_barcode(raw)
        except ShopBarcodeError as error:
            return _barcode_error(error)

    matches = resolve_all_barcodes(barcode) if barcode else []
    if matches and not data.get('allow_shared_barcode'):
        product, variant, _matched = matches[0]
        return jsonify({
            'found': True,
            'exists': True,
            'barcode': barcode,
            'message': ('This barcode already belongs to a product.'
                        if len(matches) == 1 else
                        f'This barcode already belongs to {len(matches)} products.'),
            'product': payload_for(product),
            'variant': payload_for(variant) if variant is not None else None,
            'candidates': [
                {'product': payload_for(owner),
                 'variant': payload_for(owner_variant)
                 if owner_variant is not None else None}
                for owner, owner_variant, _m in matches],
        })

    try:
        sku, already_reserved = reserve_sku(barcode, user_id=current_user_id())
    except ShopSkuError as error:
        db.session.rollback()
        return json_error(str(error), 500, 'sku_generator_failed')
    db.session.commit()

    response = {
        'found': bool(matches),
        'exists': bool(matches),
        'barcode': barcode,
        'sku': sku,
        'reserved': already_reserved,
        'sku_prefix': SKU_PREFIX,
    }
    if matches:
        response['shared'] = True
        response['candidates'] = [
            {'product': payload_for(owner),
             'variant': payload_for(owner_variant)
             if owner_variant is not None else None}
            for owner, owner_variant, _m in matches]
        response['message'] = 'Shared barcode — new SKU generated.'
    else:
        response['message'] = ('New barcode — SKU generated.'
                               if barcode else 'SKU generated.')
    return jsonify(response)


@bp.post('/products')
@require_permission('shop.products.create')
def create_product():
    data = parse_json()
    missing = required(data, 'name')
    if missing:
        return json_error(f'{", ".join(missing)} is required', 400)

    # Barcode first: it decides whether this is a brand new row at all, and a
    # create retried after a lost response has to report the product it made
    # rather than a bare duplicate-SKU complaint.
    try:
        incoming_barcode = _incoming_barcode(data)
    except ShopBarcodeError as error:
        return _barcode_error(error)
    if incoming_barcode:
        conflict = _duplicate_barcode_error(
            barcode_candidates(incoming_barcode),
            allow_shared=bool(data.get('allow_shared_barcode')))
        if conflict is not None:
            return _barcode_error(conflict)

    sku, error = _resolve_sku(data, incoming_barcode)
    if error:
        return error
    clash, clash_kind = _sku_clash(sku)
    if clash is not None:
        return _duplicate_sku_error(clash, sku, clash_kind)

    status = data.get('status', 'active')
    if status not in SHOP_PRODUCT_STATUSES:
        return json_error('Invalid product status', 400)

    product = ShopProduct(
        sku=sku, name=data['name'],
        description=data.get('description'),
        category_id=data.get('category_id'), brand_id=data.get('brand_id'),
        supplier_id=data.get('supplier_id'),
        unit=data.get('unit') or 'pcs',
        purchase_cost=data.get('purchase_cost') or 0,
        selling_price=data.get('selling_price') or 0,
        min_selling_price=data.get('min_selling_price'),
        min_stock_level=int(data.get('min_stock_level') or 0),
        reorder_level=int(data.get('reorder_level') or 0),
        reorder_quantity=int(data.get('reorder_quantity') or 0),
        status=status,
        is_serialized=bool(data.get('is_serialized', False)),
        is_bundle=bool(data.get('is_bundle', False)),
        warranty_months=int(data.get('warranty_months') or 0),
        warranty_provider=data.get('warranty_provider'),
        warranty_terms=data.get('warranty_terms'),
        image_path=data.get('image_path') or data.get('image_url'),
        created_by=current_user_id(),
    )
    try:
        _apply_barcode_payload(product, data, is_product=True)
    except ShopStockError as error:
        return _stock_error(error)
    db.session.add(product)
    db.session.flush()
    # Attributes, variants and bundles raise ShopStockError (the barcode
    # subclass is one of them) — catching only that subclass left the rest to
    # bubble up as a 500 instead of the documented 4xx payload.
    try:
        _apply_product_attributes(product, data.get('attributes'))
        _apply_variants(product, data.get('variants'),
                                allow_shared=bool(data.get('allow_shared_barcode')))
        _apply_bundle(product, data.get('bundle_items'))
        if not product.barcode and data.get('auto_barcode'):
            register_generated_barcode(product, is_product=True,
                                       created_by=current_user_id())
    except ShopStockError as error:
        return _stock_error(error)
    # The SKU this row consumed is spent — drop its hold so the table only
    # ever lists reservations still waiting for a form to be saved. Part of
    # the same transaction: if creation fails, so does the release. Scoped to
    # this creator so a shared barcode never clears someone else's pending form.
    consume_reservation(sku, product.barcode, user_id=current_user_id())
    db.session.commit()
    audit('shop_product_created', 'shop_product', product.id,
          new_value=payload_for(product))
    return jsonify({'product': payload_for(product, stock=product_stock(product.id))}), 201


@bp.patch('/products/<int:product_id>')
@require_permission('shop.products.edit')
def update_product(product_id):
    product = ShopProduct.query.get(product_id)
    if not product:
        return json_error('Product not found', 404)
    data = parse_json()
    previous = payload_for(product)
    reason = data.get('reason') or data.get('price_reason')

    if data.get('sku') and data['sku'] != product.sku:
        new_sku = str(data['sku']).strip()
        problem = _sku_format_error(new_sku)
        if problem:
            return json_error(problem, 400, 'invalid_sku')
        clash, clash_kind = _sku_clash(new_sku, exclude_product_id=product.id)
        if clash is not None:
            return _duplicate_sku_error(clash, new_sku, clash_kind)
        product.sku = new_sku
    if {'barcode', 'barcode_format', 'barcode_type'} & set(data):
        try:
            _apply_barcode_payload(product, data, is_product=True)
        except ShopStockError as error:
            return _stock_error(error)
    for field in ('name', 'description', 'category_id', 'brand_id', 'supplier_id',
                  'unit', 'warranty_provider', 'warranty_terms'):
        if field in data:
            setattr(product, field, data.get(field))
    for field in ('min_stock_level', 'reorder_level', 'reorder_quantity',
                  'warranty_months'):
        if field in data:
            setattr(product, field, int(data.get(field) or 0))
    if 'min_selling_price' in data:
        product.min_selling_price = data.get('min_selling_price')
    if 'is_serialized' in data:
        product.is_serialized = bool(data['is_serialized'])
    if 'image_path' in data or 'image_url' in data:
        product.image_path = data.get('image_path') or data.get('image_url')
    if 'status' in data:
        if data['status'] not in SHOP_PRODUCT_STATUSES:
            return json_error('Invalid product status', 400)
        product.status = data['status']

    if 'selling_price' in data:
        new_price = data.get('selling_price') or 0
        if product.min_selling_price is not None and \
                float(new_price) < float(product.min_selling_price):
            return json_error(
                'Selling price is below the configured minimum selling price', 400)
        _record_price_history(product, 'selling_price', product.selling_price,
                              new_price, reason)
        product.selling_price = new_price
    if 'purchase_cost' in data:
        new_cost = data.get('purchase_cost') or 0
        _record_price_history(product, 'purchase_cost', product.purchase_cost,
                              new_cost, reason)
        product.purchase_cost = new_cost

    try:
        _apply_product_attributes(product, data.get('attributes'))
        _apply_variants(product, data.get('variants'),
                                allow_shared=bool(data.get('allow_shared_barcode')))
        _apply_bundle(product, data.get('bundle_items'))
    except ShopStockError as error:
        return _stock_error(error)
    db.session.commit()
    audit('shop_product_updated', 'shop_product', product.id,
          previous_value=previous, new_value=payload_for(product))
    return jsonify({'product': payload_for(product, stock=product_stock(product.id))})


@bp.post('/products/<int:product_id>/status')
@require_permission('shop.products.archive')
def set_product_status(product_id):
    product = ShopProduct.query.get(product_id)
    if not product:
        return json_error('Product not found', 404)
    data = parse_json()
    status = data.get('status')
    if status not in SHOP_PRODUCT_STATUSES:
        return json_error('Invalid product status', 400)
    previous = product.status
    product.status = status
    db.session.commit()
    audit('shop_product_status', 'shop_product', product.id,
          previous_value={'status': previous}, new_value={'status': status})
    return jsonify({'product': payload_for(product)})


@bp.delete('/products/<int:product_id>')
@require_permission('shop.products.archive')
def delete_product(product_id):
    """Archive a product (soft delete).

    Sales, stock movements, receipts and warranty records all reference the
    row, so it is never removed — archiving takes it out of the catalogue,
    the POS picker and new purchase orders while history stays queryable.
    """
    product = ShopProduct.query.get(product_id)
    if not product:
        return json_error('Product not found', 404)
    if product.status == 'archived':
        return json_error('Product is already archived', 409, 'already_archived')
    previous = payload_for(product)
    product.status = 'archived'
    db.session.commit()
    audit('shop_product_archived', 'shop_product', product.id,
          previous_value=previous, new_value=payload_for(product))
    return jsonify({'product': payload_for(product), 'archived': True})


# ── variants ─────────────────────────────────────────────────────────────────

@bp.patch('/variants/<int:variant_id>')
@require_permission('shop.products.edit')
def update_variant(variant_id):
    variant = ShopProductVariant.query.get(variant_id)
    if not variant:
        return json_error('Variant not found', 404)
    data = parse_json()
    previous = payload_for(variant)
    if data.get('name'):
        variant.name = data['name']
    if 'attributes' in data:
        variant.attributes = data.get('attributes') or {}
    if {'barcode', 'barcode_format', 'barcode_type'} & set(data):
        try:
            _apply_barcode_payload(variant, data, is_product=False)
        except ShopBarcodeError as error:
            return _barcode_error(error)
    if 'is_active' in data:
        variant.is_active = bool(data['is_active'])
    if 'selling_price' in data:
        _record_price_history(variant.product, 'variant_selling_price',
                              variant.selling_price, data.get('selling_price'),
                              data.get('reason'), variant_id=variant.id)
        variant.selling_price = data.get('selling_price')
    if 'purchase_cost' in data:
        _record_price_history(variant.product, 'variant_purchase_cost',
                              variant.purchase_cost, data.get('purchase_cost'),
                              data.get('reason'), variant_id=variant.id)
        variant.purchase_cost = data.get('purchase_cost')
    db.session.commit()
    audit('shop_variant_updated', 'shop_variant', variant.id,
          previous_value=previous, new_value=payload_for(variant))
    return jsonify({'variant': payload_for(variant)})
