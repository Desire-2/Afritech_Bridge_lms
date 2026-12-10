"""Variation-level identity, guided stock intake and printable label sheets.

Covers the shop workflow end to end:

A. five sellable variations each get their own SKU *and* barcode;
B. restocking reuses the barcode and only raises quantity;
C. a guided intake is one transaction and rolls back every line on failure;
D. generated codes are DB-unique across products and variants;
E. an assigned barcode becomes immutable after its first stock movement;
F. the label API resolves one row per variation, unit/custom copies and
   missing-code generation under the right permission;
G. scanning a variation label resolves that exact variation for the POS;
H. manual catalogue search finds the parent through a variation code/SKU;
I. intake and code-generation permissions are enforced server-side;
J. every generated code and posted intake is audited;
K. low-stock alerts are variation-specific and name the variation.

The final class walks the requested scenario: add five variations, print the
sheet, sell one Gold, receive 15 more Gold → 34 on hand.
"""
import re

import pytest
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    AuditLog, ShopBarcodeIdentifier, ShopInventoryBalance, ShopProduct,
    ShopProductVariant, ShopSale, ShopStockAlert, ShopStockIntake,
    ShopStockMovement,
)
from app.services.barcode import (
    ShopBarcodeError, format_generated_barcode, generate_internal_barcode,
    register_generated_barcode,
)
from app.services.shop_alerts import shop_stock_alert

from .test_shop import (
    _branch, _cash_method, _create_product, _shop_user, _tag,
)

GENERATED_RE = re.compile(r'^ATB\d{10}$')
INTake_URL = '/api/shop/inventory/intakes'
LABEL_URL = '/api/shop/barcode-labels'


# ── helpers ─────────────────────────────────────────────────────────────────

def _create_family(client, hdr, colours=5, *, reorder=0, price=5000,
                   cost=2000, barcode_for_first=None):
    """One product with N active variations; no caller-supplied SKUs/codes."""
    tag = _tag()
    variants = []
    for index, colour in enumerate(colours if isinstance(colours, list)
                                   else [f'Colour {i + 1}' for i in range(colours)]):
        entry = {
            'name': colour,
            'attributes': {'colour': colour},
            'selling_price': price,
            'purchase_cost': cost,
        }
        if index == 0 and barcode_for_first is not None:
            entry['barcode'] = barcode_for_first
        variants.append(entry)
    body = {
        'name': f'Phone cover {tag}',
        'auto_barcode': True,
        'selling_price': price,
        'purchase_cost': cost,
        'reorder_level': reorder,
        'variants': variants,
    }
    r = client.post('/api/shop/products', headers=hdr, json=body)
    assert r.status_code == 201, r.get_data(as_text=True)
    product_id = r.get_json()['product']['id']
    r = client.get(f'/api/shop/products/{product_id}', headers=hdr)
    assert r.status_code == 200, r.get_data(as_text=True)
    product = r.get_json()['product']
    return product, product['variants']


def _intake(client, hdr, product, lines, *, branch=None, supplier_id=None):
    """Post a guided receipt; ``lines`` is [(variant, qty, cost?)]."""
    items = []
    for line in lines:
        variant, quantity = line[0], line[1]
        cost = line[2] if len(line) > 2 else None
        entry = {'product_id': product['id'],
                 'variant_id': variant['id'] if variant else None,
                 'quantity': quantity}
        if cost is not None:
            entry['unit_cost'] = cost
        items.append(entry)
    body = {'branch_id': branch or _branch('HQ'), 'items': items}
    if supplier_id:
        body['supplier_id'] = supplier_id
    return client.post(INTake_URL, headers=hdr, json=body)


def _balance(product_id, variant_id, branch=None):
    row = ShopInventoryBalance.query.filter_by(
        product_id=product_id, variant_id=variant_id,
        branch_id=branch or _branch('HQ')).first()
    return int(row.quantity) if row else 0


def _sale_one(client, hdr, product, variant, *, barcode=None):
    payload = {
        'branch_id': _branch('HQ'),
        'items': [{
            'product_id': product['id'], 'variant_id': variant['id'],
            'quantity': 1, 'tax_rate': 0,
            'unit_price': variant.get('selling_price') or product['selling_price'],
        }],
        'payments': [{'amount': float(variant.get('selling_price')
                                      or product['selling_price']),
                      'payment_method_id': _cash_method()}],
    }
    if barcode:
        payload['items'][0]['barcode'] = barcode
    return client.post('/api/shop/sales', headers=hdr, json=payload)


# ── A. identity per variation ───────────────────────────────────────────────

class TestVariationIdentity:
    def test_five_variations_get_unique_sku_and_barcode(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 5)

        assert len(variants) == 5
        skus = [v['sku'] for v in variants]
        codes = [v['barcode'] for v in variants]
        assert len(set(skus)) == 5, skus
        assert len(set(codes)) == 5, codes
        assert all(GENERATED_RE.match(code or '') for code in codes), codes
        assert all(code != product['barcode'] for code in codes)

        registry = ShopBarcodeIdentifier.query.filter(
            ShopBarcodeIdentifier.barcode.in_(codes)).all()
        assert len(registry) == 5
        assert {row.variant_id for row in registry} == {v['id'] for v in variants}

    def test_new_variation_can_opt_out_and_keep_its_own_code(self, client, admin_hdr):
        product, variants = _create_family(
            client, admin_hdr, 1, barcode_for_first=f'SHOP-{_tag()}')

        assert variants[0]['barcode'].startswith('SHOP-')
        assert ShopBarcodeIdentifier.query.filter_by(
            barcode=variants[0]['barcode']).first() is None

    def test_generated_format_is_shared_with_the_service(self):
        assert format_generated_barcode(7) == 'ATB0000000007'
        assert GENERATED_RE.match(format_generated_barcode(123))


# ── B. restock reuses the identifier ────────────────────────────────────────

class TestRestockReusesIdentifier:
    def test_second_receipt_keeps_code_and_only_raises_quantity(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 1)
        variant = variants[0]
        code = variant['barcode']
        registry_before = ShopBarcodeIdentifier.query.count()

        first = _intake(client, admin_hdr, product, [(variant, 2, 2000)])
        second = _intake(client, admin_hdr, product, [(variant, 3, 2100)])

        assert first.status_code == 201, first.get_data(as_text=True)
        assert second.status_code == 201, second.get_data(as_text=True)
        assert _balance(product['id'], variant['id']) == 5

        fresh = ShopProductVariant.query.get(variant['id'])
        assert fresh.barcode == code
        assert ShopBarcodeIdentifier.query.count() == registry_before
        assert ShopBarcodeIdentifier.query.filter_by(barcode=code).count() == 1

        movements = ShopStockMovement.query.filter_by(
            variant_id=variant['id'], movement_type='purchase').all()
        assert len(movements) == 2
        assert all(m.quantity > 0 for m in movements)


# ── C. guided intake is transactional ───────────────────────────────────────

class TestGuidedIntakeTransaction:
    def test_preview_is_read_only_and_posts_nothing(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 2)
        before_intakes = ShopStockIntake.query.count()
        before_movements = ShopStockMovement.query.count()

        r = client.post(f'{INTake_URL}/preview', headers=admin_hdr, json={
            'branch_id': _branch('HQ'),
            'items': [{'product_id': product['id'],
                       'variant_id': variants[0]['id'], 'quantity': 4}],
        })
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()
        assert body['line_count'] == 1 and body['units'] == 4
        assert body['items'][0]['barcode_action'] == 'reuse'
        assert ShopStockIntake.query.count() == before_intakes
        assert ShopStockMovement.query.count() == before_movements
        assert _balance(product['id'], variants[0]['id']) == 0

    def test_a_bad_line_rolls_back_the_whole_receipt(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 2)
        before_intakes = ShopStockIntake.query.count()
        before_movements = ShopStockMovement.query.count()

        r = client.post(INTake_URL, headers=admin_hdr, json={
            'branch_id': _branch('HQ'),
            'items': [
                {'product_id': product['id'], 'variant_id': variants[0]['id'],
                 'quantity': 3, 'unit_cost': 2000},
                {'product_id': product['id'], 'variant_id': variants[1]['id'],
                 'quantity': 0, 'unit_cost': 2000},
            ],
        })
        assert r.status_code == 400, r.get_data(as_text=True)
        assert ShopStockIntake.query.count() == before_intakes
        assert ShopStockMovement.query.count() == before_movements
        assert _balance(product['id'], variants[0]['id']) == 0
        assert _balance(product['id'], variants[1]['id']) == 0

    def test_successful_intake_returns_one_document_with_lines(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 3)
        r = _intake(client, admin_hdr, product,
                    [(variants[0], 2, 2000), (variants[1], 5, 2100)])
        assert r.status_code == 201, r.get_data(as_text=True)
        intake = r.get_json()['intake']
        assert re.match(r'^GRN-\d{8}-\d{4}$', intake['intake_number'])
        assert intake['item_count'] == 2 and intake['units'] == 7
        assert len(intake['items']) == 2
        assert {line['variant_id'] for line in intake['items']} == {
            variants[0]['id'], variants[1]['id']}


# ── D. database-level uniqueness for generated codes ────────────────────────

class TestGeneratedCodeUniqueness:
    def test_registry_rejects_a_second_row_with_the_same_code(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 2)
        existing = variants[0]

        with pytest.raises(IntegrityError):
            with db.session.begin_nested():
                db.session.add(ShopBarcodeIdentifier(
                    barcode=existing['barcode'], barcode_format='CODE_128',
                    barcode_type='internal', product_id=product['id'],
                    variant_id=variants[1]['id'], source='test'))
                db.session.flush()

    def test_generator_refuses_a_code_already_owned(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 2)
        taken = variants[0]['barcode']
        target = ShopProductVariant.query.get(variants[1]['id'])
        target.barcode = None
        db.session.flush()

        with pytest.raises(ShopBarcodeError):
            register_generated_barcode(target, is_product=False,
                                       value=taken, source='test')
        db.session.rollback()
        assert ShopProduct.query.get(product['id']) is not None


# ── E. immutable after use ──────────────────────────────────────────────────

class TestBarcodeImmutability:
    def test_code_cannot_be_changed_or_cleared_after_stock_moves(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 1)
        variant = variants[0]
        assert _intake(client, admin_hdr, product, [(variant, 1)]).status_code == 201

        r = client.post(f"/api/shop/products/{product['id']}/barcode",
                        headers=admin_hdr, json={
                            'variant_id': variant['id'],
                            'barcode': f'CHANGED-{_tag()}',
                        })
        assert r.status_code == 409, r.get_data(as_text=True)
        assert r.get_json()['code'] == 'barcode_locked'

        r = client.post(f"/api/shop/products/{product['id']}/barcode",
                        headers=admin_hdr, json={
                            'variant_id': variant['id'], 'barcode': '',
                        })
        assert r.status_code == 409, r.get_data(as_text=True)
        assert ShopProductVariant.query.get(variant['id']).barcode == variant['barcode']

    def test_super_admin_forced_correction_is_explicit(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 1)
        variant = variants[0]
        original_code = variant['barcode']
        assert _intake(client, admin_hdr, product, [(variant, 1)]).status_code == 201
        fresh = generate_internal_barcode()

        r = client.post(f"/api/shop/products/{product['id']}/barcode",
                        headers=admin_hdr, json={
                            'variant_id': variant['id'], 'barcode': fresh,
                            'force_barcode_change': True,
                            'reason': 'label printer misprint',
                        })
        assert r.status_code == 200, r.get_data(as_text=True)
        assert ShopProductVariant.query.get(variant['id']).barcode == fresh
        assert AuditLog.query.filter_by(
            action='shop_barcode_changed',
            entity_id=str(variant['id'])).first() is not None
        # The retired code leaves the registry and the new one joins it.
        assert ShopBarcodeIdentifier.query.filter_by(
            barcode=original_code).first() is None
        moved = ShopBarcodeIdentifier.query.filter_by(barcode=fresh).first()
        assert moved is not None and moved.variant_id == variant['id']


# ── F. label API ────────────────────────────────────────────────────────────

class TestLabelApi:
    def test_one_label_per_variation_reuses_canonical_codes(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 5)
        r = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'variation',
            'items': [{'product_id': product['id'],
                       'variant_id': v['id']} for v in variants],
        })
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()
        assert body['label_count'] == 5
        assert body['generated'] == 0
        assert [row['barcode'] for row in body['labels']] == [
            v['barcode'] for v in variants]
        assert all(row['copies'] == 1 for row in body['labels'])

    def test_custom_and_unit_modes_control_copies(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 2)
        assert _intake(client, admin_hdr, product,
                       [(variants[0], 4), (variants[1], 2)]).status_code == 201

        custom = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'custom',
            'items': [{'product_id': product['id'],
                       'variant_id': variants[0]['id'], 'copies': 3}],
        })
        assert custom.status_code == 200
        assert custom.get_json()['label_count'] == 3

        unit = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'unit', 'branch_id': _branch('HQ'),
            'items': [{'product_id': product['id'],
                       'variant_id': v['id']} for v in variants],
        })
        assert unit.status_code == 200, unit.get_data(as_text=True)
        assert unit.get_json()['label_count'] == 6

    def test_unit_mode_without_a_branch_uses_total_stock(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 1)
        assert _intake(client, admin_hdr, product,
                       [(variants[0], 4)]).status_code == 201
        item = {'product_id': product['id'], 'variant_id': variants[0]['id']}

        # The label screen has no branch picker, so its default on-hand count
        # and build must both use the catalogue-wide total.
        options = client.get(LABEL_URL, headers=admin_hdr,
                             query_string={'q': product['name']})
        assert options.status_code == 200, options.get_data(as_text=True)
        row = next(r for r in options.get_json()['items']
                   if r['variant_id'] == variants[0]['id'])
        assert row['on_hand'] == 4

        built = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'unit', 'items': [item],
        })
        assert built.status_code == 200, built.get_data(as_text=True)
        assert built.get_json()['label_count'] == 4

    def test_unit_mode_labels_stock_held_at_another_branch(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 1)
        assert _intake(client, admin_hdr, product, [(variants[0], 4)],
                       branch=_branch('KGL')).status_code == 201
        item = {'product_id': product['id'], 'variant_id': variants[0]['id']}

        # A branch-pinned operator whose own shelf is empty must still see the
        # catalogue-wide total the label picker shows (stock may sit at another
        # branch). This was the reported "selected product has in hand" bug.
        attendant, _ = _shop_user(client, admin_hdr, 'shop_attendant')
        options = client.get(LABEL_URL, headers=attendant,
                             query_string={'q': product['name']})
        assert options.status_code == 200, options.get_data(as_text=True)
        row = next(r for r in options.get_json()['items']
                   if r['variant_id'] == variants[0]['id'])
        assert row['on_hand'] == 4

        built = client.post(LABEL_URL, headers=attendant, json={
            'mode': 'unit', 'items': [item],
        })
        assert built.status_code == 200, built.get_data(as_text=True)
        assert built.get_json()['label_count'] == 4

        # An explicitly requested branch still narrows the count.
        hq_only = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'unit', 'branch_id': _branch('HQ'), 'items': [item],
        })
        assert hq_only.status_code == 400, hq_only.get_data(as_text=True)
        assert hq_only.get_json()['code'] == 'no_labels'

    def test_unit_mode_with_no_stock_explains_why_nothing_prints(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 1)
        item = {'product_id': product['id'], 'variant_id': variants[0]['id']}

        empty_shelf = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'unit', 'branch_id': _branch('HQ'), 'items': [item],
        })
        assert empty_shelf.status_code == 400, empty_shelf.get_data(as_text=True)
        assert empty_shelf.get_json()['code'] == 'no_labels'

        # An explicit row count still works without stock, which is the way to
        # reprint a label for an item that is currently out of stock.
        override = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'unit', 'branch_id': _branch('HQ'),
            'items': [{**item, 'copies': 2}],
        })
        assert override.status_code == 200, override.get_data(as_text=True)
        assert override.get_json()['label_count'] == 2
        assert override.get_json()['labels'][0]['copies'] == 2

    def test_per_row_copies_override_every_mode(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 2)
        assert _intake(client, admin_hdr, product,
                       [(variants[0], 4), (variants[1], 2)]).status_code == 201

        # Variation mode defaults to one per variation, but each row can carry
        # its own count.
        mixed = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'variation',
            'items': [
                {'product_id': product['id'], 'variant_id': variants[0]['id'],
                 'copies': 6},
                {'product_id': product['id'], 'variant_id': variants[1]['id']},
            ],
        })
        assert mixed.status_code == 200, mixed.get_data(as_text=True)
        assert [row['copies'] for row in mixed.get_json()['labels']] == [6, 1]
        assert mixed.get_json()['label_count'] == 7

        # Unit mode still defaults to what is on hand, while an explicit row
        # count overrides that row only.
        unit = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'unit', 'branch_id': _branch('HQ'),
            'items': [
                {'product_id': product['id'], 'variant_id': variants[0]['id'],
                 'copies': 3},
                {'product_id': product['id'], 'variant_id': variants[1]['id']},
            ],
        })
        assert unit.status_code == 200, unit.get_data(as_text=True)
        assert [row['copies'] for row in unit.get_json()['labels']] == [3, 2]

        # A single row is clamped to the maximum, and the total run is capped.
        capped = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'variation',
            'items': [{'product_id': product['id'],
                       'variant_id': variants[0]['id'], 'copies': 501}],
        })
        assert capped.status_code == 200, capped.get_data(as_text=True)
        assert capped.get_json()['label_count'] == 500

        too_many = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'variation',
            'items': [
                {'product_id': product['id'], 'variant_id': variants[0]['id'],
                 'copies': 500},
                {'product_id': product['id'], 'variant_id': variants[1]['id'],
                 'copies': 500},
            ],
        })
        assert too_many.status_code == 400, too_many.get_data(as_text=True)
        assert too_many.get_json()['code'] == 'too_many_labels'

        invalid = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'variation',
            'items': [{'product_id': product['id'],
                       'variant_id': variants[0]['id'], 'copies': 'many'}],
        })
        assert invalid.status_code == 400
        assert invalid.get_json()['code'] == 'invalid_copies'

    def test_missing_code_is_reported_then_generated_with_permission(self, client, admin_hdr):
        product, variants = _create_family(
            client, admin_hdr, 1, barcode_for_first='')
        variant = variants[0]
        assert variant['barcode'] is None

        r = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'variation',
            'items': [{'product_id': product['id'], 'variant_id': variant['id']}],
        })
        assert r.status_code == 409, r.get_data(as_text=True)
        assert r.get_json()['code'] == 'barcode_missing'

        r = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'variation', 'generate_missing': True,
            'items': [{'product_id': product['id'], 'variant_id': variant['id']}],
        })
        assert r.status_code == 200, r.get_data(as_text=True)
        fresh = r.get_json()['labels'][0]['barcode']
        assert GENERATED_RE.match(fresh)
        assert ShopProductVariant.query.get(variant['id']).barcode == fresh
        assert r.get_json()['generated'] == 1

    def test_simple_product_labels_its_own_generated_code(self, client, admin_hdr):
        tag = _tag()
        created = client.post('/api/shop/products', headers=admin_hdr, json={
            'name': f'USB-C cable {tag}',
            'auto_barcode': True,
            'selling_price': 3500,
            'purchase_cost': 1500,
        })
        assert created.status_code == 201, created.get_data(as_text=True)
        product = created.get_json()['product']
        assert GENERATED_RE.match(product['barcode'])

        r = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'variation',
            'items': [{'product_id': product['id']}],
        })
        assert r.status_code == 200, r.get_data(as_text=True)
        row = r.get_json()['labels'][0]
        assert row['variant_id'] is None
        assert row['sku'] == product['sku']
        assert row['barcode'] == product['barcode']

    def test_labels_can_be_reprinted_unchanged(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 3)
        body = {'mode': 'variation',
                'items': [{'product_id': product['id'],
                           'variant_id': v['id']} for v in variants]}
        first = client.post(LABEL_URL, headers=admin_hdr, json=body).get_json()
        second = client.post(LABEL_URL, headers=admin_hdr, json=body).get_json()
        assert [r['barcode'] for r in first['labels']] == [
            r['barcode'] for r in second['labels']]
        assert second['generated'] == 0


# ── G/H. scan and manual search ─────────────────────────────────────────────

class TestVariationLookup:
    def test_scanning_a_variation_label_resolves_that_variation(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 3)
        target = variants[1]
        assert _intake(client, admin_hdr, product, [(target, 6)]).status_code == 201

        r = client.get(
            f"/api/shop/products/barcode/{target['barcode']}?branch_id={_branch('HQ')}",
            headers=admin_hdr)
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()
        assert body['found'] is True and body['ambiguous'] is False
        assert body['match'] == 'barcode'
        assert body['variant']['id'] == target['id']
        assert body['product']['id'] == product['id']
        assert body['available_stock'] == 6

    def test_catalogue_search_finds_parent_by_variation_barcode_or_sku(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 2)
        target = variants[0]

        by_code = client.get('/api/shop/products',
                             headers=admin_hdr,
                             query_string={'q': target['barcode']})
        assert by_code.status_code == 200
        assert product['id'] in [row['id'] for row in by_code.get_json()['items']]

        by_sku = client.get('/api/shop/products',
                            headers=admin_hdr,
                            query_string={'q': target['sku']})
        assert product['id'] in [row['id'] for row in by_sku.get_json()['items']]

    def test_label_candidate_list_is_one_row_per_variation(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 4)
        assert _intake(client, admin_hdr, product, [(variants[0], 2)]).status_code == 201
        r = client.get(LABEL_URL, headers=admin_hdr,
                       query_string={'q': product['name']})
        assert r.status_code == 200
        rows = [row for row in r.get_json()['items']
                if row['product_id'] == product['id']]
        assert len(rows) == 4
        assert all(row['barcode'] for row in rows)
        assert next(row for row in rows
                    if row['variant_id'] == variants[0]['id'])['on_hand'] == 2

    def test_newest_added_order_surfaces_recent_products_and_variations(self, client, admin_hdr):
        _create_family(client, admin_hdr, 1)
        newer, newer_variants = _create_family(client, admin_hdr, 3)

        r = client.get(LABEL_URL, headers=admin_hdr,
                       query_string={'order': 'created'})
        assert r.status_code == 200, r.get_data(as_text=True)
        items = r.get_json()['items']
        newest_rows = [row for row in items if row['product_id'] == newer['id']]
        assert newest_rows
        # The most recently created product leads the list and every row
        # carries the timestamp the front-end uses for its "New" badge.
        assert items[0]['product_id'] == newer['id']
        assert all(row['created_at'] for row in newest_rows)
        # Within a product the newest variation is listed first.
        latest_id = max(v['id'] for v in newer_variants)
        assert newest_rows[0]['variant_id'] == latest_id

        # A variation match still works with the recency query; the old
        # join + DISTINCT broke ORDER BY on PostgreSQL.
        by_variant = client.get(
            LABEL_URL, headers=admin_hdr,
            query_string={'order': 'created', 'q': newer_variants[0]['sku']})
        assert by_variant.status_code == 200, by_variant.get_data(as_text=True)
        assert any(row['variant_id'] == newer_variants[0]['id']
                   for row in by_variant.get_json()['items'])


# ── I. permissions ──────────────────────────────────────────────────────────

class TestVariationPermissions:
    def test_intake_requires_receiving_permission(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 1)
        attendant, _ = _shop_user(client, admin_hdr, 'shop_attendant')
        storekeeper, _ = _shop_user(client, admin_hdr, 'storekeeper')

        denied = _intake(client, attendant, product, [(variants[0], 1)])
        assert denied.status_code == 403, denied.get_data(as_text=True)
        allowed = _intake(client, storekeeper, product, [(variants[0], 1)])
        assert allowed.status_code == 201, allowed.get_data(as_text=True)

    def test_attendant_cannot_generate_codes_by_printing(self, client, admin_hdr):
        product, variants = _create_family(
            client, admin_hdr, 1, barcode_for_first='')
        attendant, _ = _shop_user(client, admin_hdr, 'shop_attendant')
        storekeeper, _ = _shop_user(client, admin_hdr, 'storekeeper')
        body = {'mode': 'variation', 'generate_missing': True,
                'items': [{'product_id': product['id'],
                           'variant_id': variants[0]['id']}]}

        denied = client.post(LABEL_URL, headers=attendant, json=body)
        assert denied.status_code == 403, denied.get_data(as_text=True)

        allowed = client.post(LABEL_URL, headers=storekeeper, json=body)
        assert allowed.status_code == 200, allowed.get_data(as_text=True)
        assert GENERATED_RE.match(allowed.get_json()['labels'][0]['barcode'])


# ── J. audit trail ──────────────────────────────────────────────────────────

class TestVariationAudit:
    def test_generation_and_intake_write_audit_rows(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 2)
        generated = AuditLog.query.filter_by(action='shop_barcode_generated').all()
        assert len(generated) >= 2
        entity_ids = {row.entity_id for row in generated}
        assert {str(v['id']) for v in variants} <= entity_ids

        r = _intake(client, admin_hdr, product, [(variants[0], 2)])
        assert r.status_code == 201
        intake_id = r.get_json()['intake']['id']
        row = AuditLog.query.filter_by(action='shop_stock_intake_posted',
                                       entity_id=str(intake_id)).first()
        assert row is not None
        assert variants[0]['barcode'] in (row.new_value or '')

    def test_reconciliation_report_runs_read_only(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 2)
        runner = client.application.test_cli_runner()
        result = runner.invoke(args=['shop-barcode-audit', '--json'])
        assert result.exit_code == 0, result.output
        assert 'generated_duplicates' in result.output
        assert 'missing_barcodes' in result.output
        assert ShopProductVariant.query.get(variants[0]['id']).barcode == variants[0]['barcode']

    def test_repair_fixes_generated_collisions_but_not_shared_gtins(
            self, client, admin_hdr):
        shared = f'SHARED-{_tag()}'
        first, first_variants = _create_family(
            client, admin_hdr, 2, barcode_for_first=shared)
        second, second_variants = _create_family(client, admin_hdr, 2)

        # Legacy drift that predates the registry: one rebranded product still
        # carries the same manufacturer GTIN, and another row holds a copy of a
        # generated code. Both are simulated on the columns directly.
        external_target = ShopProductVariant.query.get(second_variants[0]['id'])
        external_target.barcode = shared
        external_target.barcode_format = 'EAN_13'
        external_target.barcode_type = 'external'
        generated_target = ShopProductVariant.query.get(second_variants[1]['id'])
        generated_target.barcode = first_variants[1]['barcode']
        generated_target.barcode_format = 'CODE_128'
        generated_target.barcode_type = 'internal'
        db.session.flush()

        runner = client.application.test_cli_runner()
        result = runner.invoke(args=['shop-barcode-audit', '--repair-generated'])
        assert result.exit_code == 0, result.output
        assert 'Repaired' in result.output

        fresh = ShopProductVariant.query.get(generated_target.id).barcode
        assert fresh != first_variants[1]['barcode']
        assert GENERATED_RE.match(fresh)
        # Shared manufacturer labels keep their code; only the internal
        # collision was re-pointed.
        assert ShopProductVariant.query.get(
            first_variants[0]['id']).barcode == shared
        assert ShopProductVariant.query.get(
            external_target.id).barcode == shared
        assert ShopBarcodeIdentifier.query.filter_by(barcode=shared).first() is None


# ── K. variation-level alerts ───────────────────────────────────────────────

class TestVariationAlerts:
    def test_low_stock_alert_names_the_variation(self, client, admin_hdr):
        product, variants = _create_family(client, admin_hdr, 3, reorder=5)
        gold = variants[0]
        assert _intake(client, admin_hdr, product, [(gold, 2)]).status_code == 201

        # Only the Gold variation has a balance, and it is under the threshold.
        shop_stock_alert()

        alert = ShopStockAlert.query.filter_by(
            product_id=product['id'], variant_id=gold['id'],
            branch_id=_branch('HQ')).first()
        assert alert is not None
        assert alert.alert_type == 'low_stock'
        assert gold['name'] in alert.message
        assert str(alert.quantity) == '2'


# ── end-to-end scenario ─────────────────────────────────────────────────────

class TestEndToEndVariationWorkflow:
    def test_five_variations_labels_sale_and_restock_to_34(self, client, admin_hdr):
        product, variants = _create_family(
            client, admin_hdr, ['Gold', 'Silver', 'Blue', 'Red', 'Green'])
        gold = next(v for v in variants if v['name'] == 'Gold')
        original_code = gold['barcode']

        # 1. Receive opening stock: 20 Gold, 5 of every other colour.
        opening = _intake(client, admin_hdr, product, [
            (variants[0], 20, 2000),
            (variants[1], 5, 2000),
            (variants[2], 5, 2000),
            (variants[3], 5, 2000),
            (variants[4], 5, 2000),
        ])
        assert opening.status_code == 201, opening.get_data(as_text=True)
        assert _balance(product['id'], gold['id']) == 20

        # 2. Print a single sheet with one label per variation.
        sheet = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'variation',
            'items': [{'product_id': product['id'],
                       'variant_id': v['id']} for v in variants],
        })
        assert sheet.status_code == 200, sheet.get_data(as_text=True)
        assert sheet.get_json()['label_count'] == 5
        assert len({row['barcode'] for row in sheet.get_json()['labels']}) == 5

        # 3. Scan the Gold label and sell exactly one unit through the POS.
        sale = _sale_one(client, admin_hdr, product, gold,
                         barcode=original_code)
        assert sale.status_code == 201, sale.get_data(as_text=True)
        sale_body = sale.get_json()['sale']
        assert sale_body['items'][0]['variant_id'] == gold['id']
        assert ShopSale.query.get(sale_body['id']) is not None
        assert _balance(product['id'], gold['id']) == 19

        # 4. Receive 15 more Gold — same code, 34 on hand.
        restock = _intake(client, admin_hdr, product, [(gold, 15, 2200)])
        assert restock.status_code == 201, restock.get_data(as_text=True)
        assert _balance(product['id'], gold['id']) == 34
        assert ShopProductVariant.query.get(gold['id']).barcode == original_code

        # 5. A reprint still carries the original five codes.
        reprint = client.post(LABEL_URL, headers=admin_hdr, json={
            'mode': 'variation',
            'items': [{'product_id': product['id'],
                       'variant_id': v['id']} for v in variants],
        }).get_json()
        assert next(row['barcode'] for row in reprint['labels']
                    if row['variant_id'] == gold['id']) == original_code
        assert ShopStockIntake.query.filter_by(
            branch_id=_branch('HQ')).count() >= 2
