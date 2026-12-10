"""The unknown-barcode queue: codes a scanner saw but the catalogue lacks.

Every miss on ``GET /products/barcode/<value>`` (with a ``context``) lands
here so catalogue holders can see what the shop floor keeps scanning before
it is registered.
"""
from flask import Blueprint, jsonify, request
from sqlalchemy import func

from ...extensions import db
from ...models import (
    ShopProduct, ShopProductVariant, ShopUnknownBarcode,
    SHOP_UNKNOWN_BARCODE_CONTEXTS, SHOP_UNKNOWN_BARCODE_STATUSES,
)
from ...auth.auth import (
    require_permission, require_any_permission, current_user,
)
from ...services.audit import audit
from ...services.barcode import (
    normalize_barcode, register_generated_barcode, ShopBarcodeError,
)
from ...services.shop_inventory import ShopStockError
from ..helpers import json_error, paginate, paginate_response, parse_json
from .common import resolve_branch

bp = Blueprint('shop_unknown_barcodes', __name__, url_prefix='/api/shop')


@bp.get('/unknown-barcodes')
@require_any_permission('shop.products.view', 'shop.settings.manage')
def list_unknown_barcodes():
    """The queue as the shop floor left it, newest scan first.

    ``status`` defaults to ``open`` so the actionable rows are what a
    catalogue holder sees; pass ``status=all`` to see every row.
    """
    status = request.args.get('status', 'open')
    query = ShopUnknownBarcode.query
    if status and status != 'all':
        if status not in SHOP_UNKNOWN_BARCODE_STATUSES:
            return json_error(
                f'status must be one of {", ".join(SHOP_UNKNOWN_BARCODE_STATUSES)}',
                400, 'invalid_status')
        query = query.filter_by(status=status)
    context = request.args.get('context')
    if context:
        if context not in SHOP_UNKNOWN_BARCODE_CONTEXTS:
            return json_error(
                f'context must be one of {", ".join(SHOP_UNKNOWN_BARCODE_CONTEXTS)}',
                400, 'invalid_context')
        query = query.filter_by(context=context)
    branch_id = request.args.get('branch_id', type=int)
    if branch_id:
        query = query.filter_by(branch_id=branch_id)
    term = request.args.get('q') or request.args.get('barcode')
    if term:
        try:
            code = normalize_barcode(term)
        except ShopBarcodeError as error:
            return json_error(error.message, error.status, error.code)
        if code:
            query = query.filter(ShopUnknownBarcode.barcode.ilike(
                f'%{code}%'))
    query = query.order_by(ShopUnknownBarcode.last_seen_at.desc(),
                           ShopUnknownBarcode.id.desc())
    page = paginate(query)
    return paginate_response([row.to_dict() for row in page.items], page)


@bp.patch('/unknown-barcodes/<int:row_id>')
@require_permission('shop.products.edit')
def update_unknown_barcode(row_id):
    """Move a queued scan between open → ignored/registered.

    ``registered`` needs the product the code now belongs to, so the queue
    shows where the scan ended up.
    """
    row = ShopUnknownBarcode.query.get(row_id)
    if row is None:
        return json_error('Unknown barcode not found', 404)
    data = parse_json()
    status = data.get('status', row.status)
    if status not in SHOP_UNKNOWN_BARCODE_STATUSES:
        return json_error(
            f'status must be one of {", ".join(SHOP_UNKNOWN_BARCODE_STATUSES)}',
            400, 'invalid_status')
    raw_product = data.get('product_id', data.get('resolved_product_id'))
    if raw_product in (None, ''):
        product_id = None
    else:
        try:
            product_id = int(raw_product)
        except (TypeError, ValueError):
            return json_error('Invalid product_id', 400, 'invalid_product')
        product = ShopProduct.query.get(product_id)
        if product is None:
            return json_error('Product not found', 404, 'product_not_found')
    if status == 'registered' and product_id is None:
        return json_error('A registered barcode needs product_id', 400,
                          'resolved_product_required')
    previous = {'status': row.status,
                'resolved_product_id': row.resolved_product_id}
    row.status = status
    row.resolved_product_id = product_id
    if status != previous['status'] or \
            product_id != previous['resolved_product_id']:
        audit('shop_unknown_barcode_registered' if status == 'registered'
              else 'shop_unknown_barcode_status_changed',
              'shop_unknown_barcode', row.id,
              previous_value=previous,
              new_value={'status': row.status,
                         'resolved_product_id': row.resolved_product_id})
    db.session.commit()
    return jsonify({'unknown_barcode': row.to_dict()})


# ── printable label sheets ──────────────────────────────────────────────────

LABEL_MODES = ('variation', 'unit', 'custom')
MAX_LABELS = 500


def _label_target(entry):
    """Resolve one label request to (product, variant, target row)."""
    raw_product = entry.get('product_id')
    if raw_product in (None, ''):
        raise ShopBarcodeError('Each label needs product_id', 400,
                               'product_required')
    try:
        product_id = int(raw_product)
    except (TypeError, ValueError):
        raise ShopBarcodeError('Invalid product_id', 400, 'invalid_product')
    product = ShopProduct.query.get(product_id)
    if product is None:
        raise ShopBarcodeError('Product not found', 404, 'product_not_found')

    variant = None
    raw_variant = entry.get('variant_id')
    if raw_variant not in (None, ''):
        try:
            variant_id = int(raw_variant)
        except (TypeError, ValueError):
            raise ShopBarcodeError('Invalid variant_id', 400, 'invalid_variant')
        variant = ShopProductVariant.query.get(variant_id)
        if variant is None or variant.product_id != product.id:
            raise ShopBarcodeError('Variant not found for that product', 404,
                                   'variant_not_found')
    if variant is None and product.has_variants:
        raise ShopBarcodeError(
            f'{product.name} has variations — pick the exact variation to '
            'label.', 400, 'variant_required')
    return product, variant, variant if variant is not None else product


def _label_payload(product, variant, target, copies):
    if variant is not None:
        attributes = variant.attributes or {}
    else:
        attributes = {
            av.attribute.name if av.attribute else av.attribute_id: av.value
            for av in product.attribute_values
        }
    display_name = (f'{product.name} — {variant.name}' if variant is not None
                    else product.name)
    return {
        'product_id': product.id,
        'product': product.name,
        'category_id': product.category_id,
        'category': product.category.name if product.category else None,
        'brand_id': product.brand_id,
        'brand': product.brand.name if product.brand else None,
        'variant_id': variant.id if variant is not None else None,
        'variant': variant.name if variant is not None else None,
        'name': display_name,
        'sku': target.sku,
        'barcode': target.barcode,
        'barcode_format': target.barcode_format,
        'barcode_type': target.barcode_type or 'external',
        'attributes': attributes,
        'attribute_text': ' · '.join(
            f'{key}: {value}' for key, value in (attributes or {}).items()),
        'copies': copies,
        # The variation's own creation time: a newly added colour of an old
        # product is "newly added" too, and the pickers use this to badge and
        # sort recent rows.
        'created_at': (target.created_at.isoformat()
                       if target.created_at else None),
    }


@bp.post('/barcode-labels')
@require_any_permission('shop.products.view', 'shop.inventory.view')
def barcode_labels():
    """Resolve a selection into printable label rows.

    The browser never invents a barcode: it sends product/variant ids, mode
    and copy counts, and the backend returns the canonical identifier for
    each sellable variation. ``mode=unit`` defaults to one label per unit
    currently on hand (catalogue-wide unless a ``branch_id`` is given),
    ``mode=variation`` to one per variation and ``mode=custom`` to one. A
    per-entry ``copies`` value always wins, so the label screen can mix
    quantities in a single sheet. Missing codes are only generated when the
    caller also holds ``shop.products.edit`` and opted in with
    ``generate_missing`` — a sales user cannot mint codes by printing.
    """
    data = parse_json()
    entries = data.get('items') or []
    if not isinstance(entries, list) or not entries:
        return json_error('Select at least one variation to label', 400,
                          'items_required')
    mode = data.get('mode') or 'variation'
    if mode not in LABEL_MODES:
        return json_error(f'mode must be one of {", ".join(LABEL_MODES)}', 400,
                          'invalid_mode')
    generate_missing = bool(data.get('generate_missing'))
    user = current_user()
    if generate_missing and not user.has_permission('shop.products.edit'):
        return json_error('You cannot generate barcodes', 403,
                          'forbidden')

    branch = None
    if mode == 'unit':
        raw_branch = data.get('branch_id')
        if raw_branch not in (None, ''):
            try:
                # Only an explicit branch narrows the count. The label screen
                # has no branch picker, so its default must match the global
                # on-hand figure shown in the picker and the catalogue.
                branch = resolve_branch(raw_branch)
            except ShopStockError as error:
                return json_error(error.message, error.status, error.code)

    try:
        rows = []
        total = 0
        generated = 0
        missing = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ShopBarcodeError('Each label selection must be an object',
                                       400, 'invalid_line')
            product, variant, target = _label_target(entry)
            if not target.barcode and generate_missing:
                if variant is not None:
                    register_generated_barcode(
                        variant, is_product=False, created_by=user.id)
                else:
                    register_generated_barcode(
                        product, is_product=True, created_by=user.id)
                generated += 1
            if not target.barcode:
                missing.append({'product_id': product.id,
                                'variant_id': variant.id if variant else None,
                                'sku': target.sku})
                continue

            # The mode sets the default quantity for a row. A per-row count
            # from the label screen overrides it for that variation only, so
            # an operator can print 6 of one variation and 2 of another in
            # the same sheet without splitting the print run.
            if mode == 'unit':
                from ...models import ShopInventoryBalance
                q = ShopInventoryBalance.query.filter_by(
                    product_id=product.id,
                    variant_id=variant.id if variant is not None else None)
                if branch is not None:
                    q = q.filter_by(branch_id=branch.id)
                copies = sum(int(b.quantity or 0) for b in q.all())
            else:
                copies = 1
            requested_copies = entry.get('copies')
            if requested_copies not in (None, ''):
                try:
                    copies = int(requested_copies)
                except (TypeError, ValueError):
                    raise ShopBarcodeError('Copies must be a number', 400,
                                           'invalid_copies')
            copies = max(0, min(copies, MAX_LABELS))
            total += copies
            if total > MAX_LABELS:
                raise ShopBarcodeError(
                    f'A single print run is limited to {MAX_LABELS} labels',
                    400, 'too_many_labels')
            if copies:
                rows.append(_label_payload(product, variant, target, copies))

        if missing:
            db.session.rollback()
            return jsonify({
                'error': 'Some selected variations have no barcode yet',
                'code': 'barcode_missing',
                'missing': missing,
            }), 409
        if not rows:
            db.session.rollback()
            raise ShopBarcodeError(
                'No labels to print. In "1 per unit on hand" mode, products with '
                'no stock produce no labels — set a Labels count for the rows you '
                'want to print, or switch the default quantity.',
                400, 'no_labels')
        if generated:
            db.session.commit()
            audit('shop_barcode_labels_generated', 'shop_barcode_identifier',
                  None, new_value={'count': generated})
        return jsonify({'labels': rows, 'label_count': total,
                        'mode': mode, 'generated': generated})
    except ShopStockError as error:
        db.session.rollback()
        return json_error(error.message, error.status, error.code)


@bp.get('/barcode-labels')
@require_any_permission('shop.products.view', 'shop.inventory.view')
def barcode_label_options():
    """Sellable variations with their identifier and on-hand quantity.

    One row per variation (or per simple product), so the label screen can
    offer "one label per variation" and "one label per unit" without loading
    every product detail page one by one. ``order=created`` puts the most
    recently added sellable variation first; the default is name order.
    """
    from ...models import ShopInventoryBalance
    # Match the build endpoint: only an explicit branch narrows the count.
    # The label screen has no branch picker, so its default "on hand" is the
    # same catalogue-wide figure shown on the catalogue and POS product lists.
    branch_id = None
    raw_branch = request.args.get('branch_id', type=int)
    if raw_branch:
        try:
            branch_id = resolve_branch(raw_branch).id
        except ShopStockError as error:
            return json_error(error.message, error.status, error.code)
    order = (request.args.get('order') or 'name').strip().lower()
    q = ShopProduct.query.filter(ShopProduct.status == 'active')
    term = (request.args.get('q') or '').strip()
    if term:
        like = f'%{term}%'
        # Search the parent columns directly and match variations through a
        # subquery instead of join + DISTINCT. DISTINCT forces any ORDER BY
        # expression into the select list, which breaks the recency sort
        # below on PostgreSQL; the subquery keeps one row per product and
        # lets newest-first also see a newly added variation of an old row.
        matching_variants = db.select(ShopProductVariant.product_id).where(
            db.or_(
                ShopProductVariant.name.ilike(like),
                ShopProductVariant.sku.ilike(like),
                ShopProductVariant.barcode.ilike(like),
            ))
        q = q.filter(db.or_(
            ShopProduct.name.ilike(like), ShopProduct.sku.ilike(like),
            ShopProduct.barcode.ilike(like),
            ShopProduct.id.in_(matching_variants),
        ))
    if order == 'created':
        # "Newest added" is a property of the sellable row, not only of the
        # parent. Use the latest active variation timestamp so a colour added
        # to an existing product still rises to the top of the intake picker.
        latest_variant = (
            db.select(func.max(ShopProductVariant.created_at))
            .where(ShopProductVariant.product_id == ShopProduct.id)
            .where(ShopProductVariant.is_active.is_(True))
            .correlate(ShopProduct)
            .scalar_subquery()
        )
        q = q.order_by(
            func.coalesce(latest_variant, ShopProduct.created_at).desc(),
            ShopProduct.created_at.desc(),
            ShopProduct.id.desc(),
        )
    else:
        q = q.order_by(ShopProduct.name, ShopProduct.id)
    rows = []
    for product in q.limit(300).all():
        variants = [v for v in product.variants if v.is_active]
        if order == 'created':
            # Within a product, show the most recently added sellable row
            # first so the picker matches the sheet order operators expect.
            variants.sort(
                key=lambda v: (v.created_at or product.created_at, v.id),
                reverse=True,
            )
        targets = variants or [None]
        for variant in targets:
            target = variant if variant is not None else product
            balance_q = ShopInventoryBalance.query.filter_by(
                product_id=product.id, variant_id=variant.id if variant else None)
            if branch_id:
                balance_q = balance_q.filter_by(branch_id=branch_id)
            on_hand = sum(int(b.quantity or 0) for b in balance_q.all())
            rows.append({
                **_label_payload(product, variant, target, 0),
                'on_hand': on_hand,
                'has_variants': bool(variants),
            })
    return jsonify({'items': rows, 'total': len(rows)})
