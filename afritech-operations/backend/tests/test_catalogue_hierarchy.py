"""Search-first catalogue hierarchy and variation-price guarantees.

Covers the identity chain ``category -> product type -> brand -> device model
-> product -> variation`` plus the rule that every sellable variation owns its
selling price. Also exercises the create-new path of guided bulk intake.
"""
import re
import uuid

from app.extensions import db
from app.models import (
    ShopBarcodeIdentifier, ShopInventoryBalance, ShopProduct,
    ShopProductPriceHistory, ShopProductVariant, ShopSale, ShopSaleItem,
    ShopStockMovement,
)

from .test_shop import (
    _branch, _cash_method, _create_product, _login, _shop_user, _tag,
)

GENERATED_RE = re.compile(r'^ATB\d{10}$')


def _code(prefix):
    return f'{prefix}-{uuid.uuid4().hex[:8].upper()}'


def _category(client, hdr):
    r = client.post('/api/shop/categories', headers=hdr, json={
        'name': f'Category {_tag()}', 'code': _code('CAT'),
    })
    assert r.status_code == 201, r.get_data(as_text=True)
    return r.get_json()['category']


_SEEDED_BRANDS = []


def _brand(client, hdr, index=0):
    """Reuse a seeded brand.

    Brand rows are global reference data and the brand-analysis test expects
    every brand to carry products. Creating throwaway brands here would leak
    into it (route commits end the test savepoint), so pick existing rows.
    """
    if not _SEEDED_BRANDS:
        r = client.get('/api/shop/brands', headers=hdr)
        assert r.status_code == 200, r.get_data(as_text=True)
        _SEEDED_BRANDS.extend(r.get_json()['items'])
    assert _SEEDED_BRANDS, 'the seed must provide at least one brand'
    return _SEEDED_BRANDS[index % len(_SEEDED_BRANDS)]


def _product_type(client, hdr, category_id=None, name=None):
    r = client.post('/api/shop/product-types', headers=hdr, json={
        'name': name or f'Type {_tag()}', 'category_id': category_id,
    })
    assert r.status_code == 201, r.get_data(as_text=True)
    return r.get_json()['product_type']


def _device_model(client, hdr, brand_id, name=None):
    r = client.post('/api/shop/device-models', headers=hdr, json={
        'name': name or f'Model {_tag()}', 'brand_id': brand_id,
    })
    assert r.status_code == 201, r.get_data(as_text=True)
    return r.get_json()['device_model']


def _hierarchy(client, hdr):
    category = _category(client, hdr)
    brand = _brand(client, hdr)
    product_type = _product_type(client, hdr, category['id'])
    model = _device_model(client, hdr, brand['id'])
    return category, product_type, brand, model


def _product_payload(category, product_type, brand, model, **overrides):
    body = {
        'name': f'Device {_tag()}',
        'category_id': category['id'],
        'product_type_id': product_type['id'],
        'brand_id': brand['id'],
        'device_model_id': model['id'],
        'selling_price': 50000,
        'variants': [
            {'name': 'Black', 'attributes': {'colour': 'Black'},
             'selling_price': 50000},
            {'name': 'Gold', 'attributes': {'colour': 'Gold'},
             'selling_price': 55000},
        ],
    }
    body.update(overrides)
    return body


class TestSearchFirstHierarchy:
    def test_duplicate_labels_are_rejected_after_normalisation(self, client, admin_hdr):
        category = _category(client, admin_hdr)
        name = f'Charger {_tag()}'
        first = _product_type(client, admin_hdr, category['id'], name=name)

        r = client.post('/api/shop/product-types', headers=admin_hdr, json={
            'name': f'  {name.lower()}  ', 'category_id': category['id'],
        })
        assert r.status_code == 409, r.get_data(as_text=True)
        body = r.get_json()
        assert body['code'] == 'duplicate_product_type'
        assert body['existing']['id'] == first['id']

    def test_a_model_name_is_unique_inside_a_brand_only(self, client, admin_hdr):
        brand_a = _brand(client, admin_hdr, 0)
        brand_b = _brand(client, admin_hdr, 1)
        name = f'Pop {_tag()}'
        model = _device_model(client, admin_hdr, brand_a['id'], name=name)

        again = client.post('/api/shop/device-models', headers=admin_hdr, json={
            'name': f'{name.lower()} ', 'brand_id': brand_a['id'],
        })
        assert again.status_code == 409, again.get_data(as_text=True)
        assert again.get_json()['code'] == 'duplicate_device_model'

        other_brand = client.post('/api/shop/device-models', headers=admin_hdr,
                                  json={'name': name, 'brand_id': brand_b['id']})
        assert other_brand.status_code == 201, other_brand.get_data(as_text=True)
        assert other_brand.get_json()['device_model']['id'] != model['id']

    def test_mismatched_model_brand_and_type_category_are_refused(self, client, admin_hdr):
        category_a = _category(client, admin_hdr)
        category_b = _category(client, admin_hdr)
        brand_a = _brand(client, admin_hdr, 0)
        brand_b = _brand(client, admin_hdr, 1)
        product_type = _product_type(client, admin_hdr, category_a['id'])
        model_b = _device_model(client, admin_hdr, brand_b['id'])

        body = {
            'name': f'Mismatch {_tag()}', 'selling_price': 100,
            'category_id': category_a['id'],
            'product_type_id': product_type['id'],
            'brand_id': brand_a['id'],
            'device_model_id': model_b['id'],
        }
        r = client.post('/api/shop/products', headers=admin_hdr, json=body)
        assert r.status_code == 400, r.get_data(as_text=True)
        assert r.get_json()['code'] == 'model_brand_mismatch'

        body['device_model_id'] = _device_model(
            client, admin_hdr, brand_a['id'])['id']
        body['category_id'] = category_b['id']
        r = client.post('/api/shop/products', headers=admin_hdr, json=body)
        assert r.status_code == 400, r.get_data(as_text=True)
        assert r.get_json()['code'] == 'type_category_mismatch'

    def test_product_hierarchy_is_stored_and_searchable(self, client, admin_hdr):
        category, product_type, brand, model = _hierarchy(client, admin_hdr)
        r = client.post('/api/shop/products', headers=admin_hdr,
                        json=_product_payload(category, product_type, brand, model))
        assert r.status_code == 201, r.get_data(as_text=True)
        product = r.get_json()['product']
        assert product['product_type_id'] == product_type['id']
        assert product['device_model_id'] == model['id']
        assert product['brand'] == brand['name']

        r = client.get('/api/shop/products', headers=admin_hdr,
                       query_string={'product_type_id': product_type['id']})
        assert r.status_code == 200
        assert [p['id'] for p in r.get_json()['items']] == [product['id']]

        r = client.get('/api/shop/products', headers=admin_hdr,
                       query_string={'device_model_id': model['id']})
        assert [p['id'] for p in r.get_json()['items']] == [product['id']]

    def test_duplicate_product_hierarchy_is_refused_unless_forced(self, client, admin_hdr):
        category, product_type, brand, model = _hierarchy(client, admin_hdr)
        payload = _product_payload(category, product_type, brand, model)
        first = client.post('/api/shop/products', headers=admin_hdr, json=payload)
        assert first.status_code == 201, first.get_data(as_text=True)

        again = client.post('/api/shop/products', headers=admin_hdr, json=payload)
        assert again.status_code == 409, again.get_data(as_text=True)
        assert again.get_json()['code'] == 'duplicate_product'

        forced = client.post('/api/shop/products', headers=admin_hdr,
                             json={**payload, 'allow_duplicate_product': True})
        assert forced.status_code == 201, forced.get_data(as_text=True)


class TestVariationPrices:
    def test_each_variation_keeps_its_own_price(self, client, admin_hdr):
        category, product_type, brand, model = _hierarchy(client, admin_hdr)
        r = client.post('/api/shop/products', headers=admin_hdr,
                        json=_product_payload(category, product_type, brand, model))
        assert r.status_code == 201, r.get_data(as_text=True)
        product = r.get_json()['product']
        detail = client.get(f'/api/shop/products/{product["id"]}', headers=admin_hdr)
        assert detail.status_code == 200
        prices = {v['name']: v['selling_price']
                  for v in detail.get_json()['product']['variants']}
        assert prices == {'Black': 50000, 'Gold': 55000}

    def test_variation_without_a_price_inherits_the_parent_once(self, client, admin_hdr):
        r = client.post('/api/shop/products', headers=admin_hdr, json={
            'name': f'Plain {_tag()}', 'selling_price': 12000,
            'variants': [{'name': 'Standard'}],
        })
        assert r.status_code == 201, r.get_data(as_text=True)
        product = r.get_json()['product']
        detail = client.get(f'/api/shop/products/{product["id"]}', headers=admin_hdr)
        assert detail.status_code == 200
        variant = detail.get_json()['product']['variants'][0]
        assert variant['selling_price'] == 12000
        assert variant['price_configured'] is True

    def test_a_sale_uses_the_variation_price_and_preserves_history(self, client, admin_hdr):
        product, variant = _create_product(client, admin_hdr, price=18000, stock=5)
        first = client.post('/api/shop/sales', headers=admin_hdr, json={
            'branch_id': _branch('HQ'),
            'items': [{'product_id': product['id'], 'variant_id': variant['id'],
                       'quantity': 1, 'tax_rate': 0}],
            'payments': [{'amount': 18000, 'payment_method_id': _cash_method()}],
        })
        assert first.status_code == 201, first.get_data(as_text=True)
        sale_id = first.get_json()['sale']['id']

        r = client.patch(f'/api/shop/products/{product["id"]}', headers=admin_hdr,
                         json={'variants': [
                             {'name': variant['name'], 'sku': variant['sku'],
                              'selling_price': 25000},
                         ]})
        assert r.status_code == 200, r.get_data(as_text=True)

        second = client.post('/api/shop/sales', headers=admin_hdr, json={
            'branch_id': _branch('HQ'),
            'items': [{'product_id': product['id'], 'variant_id': variant['id'],
                       'quantity': 1, 'tax_rate': 0}],
            'payments': [{'amount': 25000, 'payment_method_id': _cash_method()}],
        })
        assert second.status_code == 201, second.get_data(as_text=True)

        old_line = ShopSaleItem.query.filter_by(sale_id=sale_id).one()
        assert float(old_line.unit_price) == 18000
        latest = ShopSale.query.order_by(ShopSale.id.desc()).first()
        assert float(latest.items[0].unit_price) == 25000

    def test_each_variation_can_carry_its_own_purchase_cost(self, client, admin_hdr):
        category, product_type, brand, model = _hierarchy(client, admin_hdr)
        payload = _product_payload(category, product_type, brand, model)
        payload['variants'][0]['purchase_cost'] = 30000
        payload['variants'][1]['purchase_cost'] = 36000
        r = client.post('/api/shop/products', headers=admin_hdr, json=payload)
        assert r.status_code == 201, r.get_data(as_text=True)
        product = r.get_json()['product']

        detail = client.get(f'/api/shop/products/{product["id"]}', headers=admin_hdr)
        assert detail.status_code == 200
        costs = {v['name']: v['purchase_cost']
                 for v in detail.get_json()['product']['variants']}
        assert costs == {'Black': 30000, 'Gold': 36000}

    def test_editing_variations_logs_each_price_and_cost_change(self, client, admin_hdr):
        product, variant = _create_product(client, admin_hdr, price=18000, stock=1)
        detail = client.get(f'/api/shop/products/{product["id"]}', headers=admin_hdr)
        assert detail.status_code == 200
        variant = detail.get_json()['product']['variants'][0]
        db.session.get(ShopProductVariant, variant['id']).purchase_cost = 12000
        db.session.commit()

        body = {'reason': 'supplier update', 'variants': [{
            'name': variant['name'], 'sku': variant['sku'],
            'selling_price': 24000, 'purchase_cost': 15000,
        }]}
        r = client.patch(f'/api/shop/products/{product["id"]}', headers=admin_hdr,
                         json=body)
        assert r.status_code == 200, r.get_data(as_text=True)
        saved = r.get_json()['product']

        # Saving the same numbers again must not invent a second price change.
        again = client.patch(f'/api/shop/products/{product["id"]}', headers=admin_hdr,
                             json=body)
        assert again.status_code == 200, again.get_data(as_text=True)

        history = ShopProductPriceHistory.query.filter_by(
            product_id=product['id'], variant_id=variant['id']).all()
        fields = sorted(row.field for row in history)
        assert fields == ['variant_purchase_cost', 'variant_selling_price']
        assert all(row.reason == 'supplier update' for row in history)
        by_field = {row.field: row for row in history}
        assert float(by_field['variant_selling_price'].old_value) == 18000
        assert float(by_field['variant_selling_price'].new_value) == 24000
        assert float(by_field['variant_purchase_cost'].old_value) == 12000
        assert float(by_field['variant_purchase_cost'].new_value) == 15000

        detail = client.get(f'/api/shop/products/{product["id"]}', headers=admin_hdr)
        saved_variant = detail.get_json()['product']['variants'][0]
        assert saved_variant['selling_price'] == 24000
        assert saved_variant['purchase_cost'] == 15000

    def test_variation_purchase_cost_must_be_a_non_negative_number(self, client, admin_hdr):
        product, variant = _create_product(client, admin_hdr, price=18000)
        detail = client.get(f'/api/shop/products/{product["id"]}', headers=admin_hdr)
        assert detail.status_code == 200
        variant = detail.get_json()['product']['variants'][0]

        for bad_cost in (-1, 'not-a-number'):
            r = client.patch(f'/api/shop/products/{product["id"]}', headers=admin_hdr,
                             json={'variants': [{
                                 'name': variant['name'], 'sku': variant['sku'],
                                 'purchase_cost': bad_cost,
                             }]})
            assert r.status_code == 400, r.get_data(as_text=True)
            assert r.get_json()['code'] == 'invalid_cost'

        detail = client.get(f'/api/shop/products/{product["id"]}', headers=admin_hdr)
        unchanged = detail.get_json()['product']['variants'][0]
        assert unchanged['selling_price'] == 18000

    def test_pos_refuses_a_variation_with_no_stored_price(self, client, admin_hdr):
        product, variant = _create_product(client, admin_hdr, stock=2)
        row = ShopProductVariant.query.get(variant['id'])
        row.selling_price = None
        db.session.commit()

        r = client.post('/api/shop/sales', headers=admin_hdr, json={
            'branch_id': _branch('HQ'),
            'items': [{'product_id': product['id'], 'variant_id': variant['id'],
                       'quantity': 1, 'tax_rate': 0}],
            'payments': [{'amount': 0, 'payment_method_id': _cash_method()}],
        })
        assert r.status_code == 400, r.get_data(as_text=True)
        assert r.get_json()['code'] == 'selling_price_required'


class TestBulkIntakeCreatesNewModel:
    def _new_product_payload(self, client, hdr):
        category, product_type, brand, model = _hierarchy(client, hdr)
        return {
            'name': f'New intake {_tag()}',
            'category_id': category['id'],
            'product_type_id': product_type['id'],
            'brand_id': brand['id'],
            'device_model_id': model['id'],
            'selling_price': 42000,
            'purchase_cost': 30000,
            'variant': {'name': 'Blue'},
        }, category, product_type, brand, model

    def test_preview_is_read_only_for_a_new_product(self, client, admin_hdr):
        new_product, *_ = self._new_product_payload(client, admin_hdr)
        before = ShopProduct.query.count()
        r = client.post('/api/shop/inventory/intakes/preview',
                        headers=admin_hdr, json={
                            'branch_id': _branch('HQ'),
                            'items': [{'new_product': new_product, 'quantity': 3,
                                       'unit_cost': 30000}],
                        })
        assert r.status_code == 200, r.get_data(as_text=True)
        line = r.get_json()['items'][0]
        assert line['new_product'] is True
        assert line['quantity'] == 3
        assert ShopProduct.query.count() == before

    def test_post_creates_the_model_variation_stock_and_barcode(self, client, admin_hdr):
        new_product, category, product_type, brand, model = \
            self._new_product_payload(client, admin_hdr)
        before = ShopProduct.query.count()
        r = client.post('/api/shop/inventory/intakes', headers=admin_hdr, json={
            'branch_id': _branch('HQ'),
            'items': [{'new_product': new_product, 'quantity': 4,
                       'unit_cost': 30000}],
        })
        assert r.status_code == 201, r.get_data(as_text=True)
        intake = r.get_json()['intake']
        assert intake['units'] == 4
        assert ShopProduct.query.count() == before + 1

        product = ShopProduct.query.filter_by(
            name=new_product['name']).one()
        variant = product.variants[0]
        assert product.product_type_id == product_type['id']
        assert product.device_model_id == model['id']
        assert product.brand_id == brand['id']
        assert variant.selling_price == 42000
        assert variant.name == 'Blue'
        assert GENERATED_RE.match(variant.barcode)
        assert ShopBarcodeIdentifier.query.filter_by(
            barcode=variant.barcode).first() is not None

        balance = ShopInventoryBalance.query.filter_by(
            product_id=product.id, variant_id=variant.id,
            branch_id=_branch('HQ')).one()
        assert int(balance.quantity) == 4
        movement = ShopStockMovement.query.filter_by(
            reference_type='stock_intake', reference_id=intake['id']).one()
        assert movement.movement_type == 'purchase'
        assert int(movement.quantity) == 4

        # The new product must be visible in the catalogue and at the top of
        # the receiving picker immediately after the receipt commits.
        listed = client.get('/api/shop/products', headers=admin_hdr,
                            query_string={'q': new_product['name']})
        assert listed.status_code == 200, listed.get_data(as_text=True)
        assert any(row['id'] == product.id for row in listed.get_json()['items'])
        labels = client.get('/api/shop/barcode-labels', headers=admin_hdr,
                            query_string={'order': 'created'})
        assert labels.status_code == 200, labels.get_data(as_text=True)
        first = labels.get_json()['items'][0]
        assert first['product_id'] == product.id
        assert first['variant_id'] == variant.id

    def test_intake_rolls_back_the_new_product_when_a_later_line_fails(self, client, admin_hdr):
        new_product, *_ = self._new_product_payload(client, admin_hdr)
        before = ShopProduct.query.count()
        r = client.post('/api/shop/inventory/intakes', headers=admin_hdr, json={
            'branch_id': _branch('HQ'),
            'items': [
                {'new_product': new_product, 'quantity': 2, 'unit_cost': 30000},
                {'product_id': 999999, 'quantity': 1},
            ],
        })
        assert r.status_code == 404, r.get_data(as_text=True)
        assert ShopProduct.query.count() == before
        assert ShopProduct.query.filter_by(name=new_product['name']).first() is None


class TestHierarchyPermissions:
    def test_attendant_cannot_create_taxonomy(self, client, admin_hdr):
        attendant, _ = _shop_user(client, admin_hdr, 'shop_attendant')
        r = client.post('/api/shop/product-types', headers=attendant,
                        json={'name': f'Denied {_tag()}'})
        assert r.status_code == 403, r.get_data(as_text=True)

        category = _category(client, admin_hdr)
        brand = _brand(client, admin_hdr)
        r = client.post('/api/shop/device-models', headers=attendant, json={
            'name': f'Denied {_tag()}', 'brand_id': brand['id'],
            'category_id': category['id'],
        })
        assert r.status_code == 403, r.get_data(as_text=True)


class TestProductEditing:
    """Attribute values and bundle contents are editable after creation."""

    def _product(self, client, hdr, **overrides):
        body = {'name': f'Editable {_tag()}', 'selling_price': 10000}
        body.update(overrides)
        r = client.post('/api/shop/products', headers=hdr, json=body)
        assert r.status_code == 201, r.get_data(as_text=True)
        return r.get_json()['product']

    def test_attributes_are_replaced_and_existing_definitions_are_reused(self, client, admin_hdr):
        product = self._product(client, admin_hdr)

        first = client.patch(f'/api/shop/products/{product["id"]}', headers=admin_hdr,
                             json={'attributes': [
                                 {'name': 'Colour', 'value': 'Black'},
                                 {'name': 'Capacity', 'value': '128 GB'},
                             ]})
        assert first.status_code == 200, first.get_data(as_text=True)
        saved = {row['attribute']: row['value']
                 for row in first.get_json()['product']['attributes']}
        assert saved == {'Colour': 'Black', 'Capacity': '128 GB'}

        colour_id = next(row['attribute_id'] for row
                         in first.get_json()['product']['attributes']
                         if row['attribute'] == 'Colour')
        # Sending only one row drops the other and updates the kept definition
        # by id instead of minting a duplicate "Colour" attribute.
        second = client.patch(f'/api/shop/products/{product["id"]}', headers=admin_hdr,
                              json={'attributes': [
                                  {'attribute_id': colour_id, 'value': 'Gold'},
                              ]})
        assert second.status_code == 200, second.get_data(as_text=True)
        detail = client.get(f'/api/shop/products/{product["id"]}', headers=admin_hdr)
        assert detail.status_code == 200
        attributes = detail.get_json()['product']['attributes']
        assert [(row['attribute_id'], row['attribute'], row['value'])
                for row in attributes] == [(colour_id, 'Colour', 'Gold')]

    def test_bundle_components_round_trip_and_can_be_cleared(self, client, admin_hdr):
        bundle = self._product(client, admin_hdr, is_bundle=True)
        component = self._product(client, admin_hdr, name=f'Part {_tag()}', selling_price=2500, variants=[
            {'name': 'Black', 'selling_price': 2500},
        ])
        component_detail = client.get(f'/api/shop/products/{component["id"]}',
                                      headers=admin_hdr)
        assert component_detail.status_code == 200
        variant = component_detail.get_json()['product']['variants'][0]

        saved = client.patch(f'/api/shop/products/{bundle["id"]}', headers=admin_hdr,
                             json={'bundle_items': [{
                                 'component_product_id': component['id'],
                                 'component_variant_id': variant['id'],
                                 'quantity': 3,
                             }]})
        assert saved.status_code == 200, saved.get_data(as_text=True)
        items = saved.get_json()['product']['bundle_items']
        assert len(items) == 1
        assert items[0]['component_product_id'] == component['id']
        assert items[0]['component_variant_id'] == variant['id']
        assert items[0]['component_variant'] == 'Black'
        assert items[0]['component_sku'] == component['sku']
        assert items[0]['quantity'] == 3

        cleared = client.patch(f'/api/shop/products/{bundle["id"]}', headers=admin_hdr,
                               json={'bundle_items': []})
        assert cleared.status_code == 200, cleared.get_data(as_text=True)
        assert cleared.get_json()['product']['bundle_items'] == []

    def test_a_bundle_cannot_contain_itself(self, client, admin_hdr):
        bundle = self._product(client, admin_hdr, is_bundle=True)
        r = client.patch(f'/api/shop/products/{bundle["id"]}', headers=admin_hdr,
                         json={'bundle_items': [{
                             'component_product_id': bundle['id'], 'quantity': 1,
                         }]})
        assert r.status_code == 400, r.get_data(as_text=True)
        assert r.get_json()['code'] == 'invalid_bundle'
        assert 'itself' in r.get_json()['error']

        detail = client.get(f'/api/shop/products/{bundle["id"]}', headers=admin_hdr)
        assert detail.status_code == 200
        assert detail.get_json()['product']['bundle_items'] == []
