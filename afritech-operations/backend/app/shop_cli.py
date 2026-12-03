"""Shop barcode maintenance commands.

The catalogue deliberately allows one external GTIN on several rebranded
products, so duplicate barcodes are not automatically an error. This command
separates the two cases the shop cares about:

* a duplicated *generated* code (``ATB…``) is a real collision — those codes
  are supposed to name exactly one sellable variation;
* a duplicated external code is a shared manufacturer code and is reported,
  but left alone;
* active variations without any code are listed so they can be labelled.

It is read-only by default. ``--repair-generated`` reassigns every generated
collision after the first owner to a fresh code, writing an audit row per
change; no external code is ever touched.
"""
import json

import click
from flask.cli import with_appcontext

from .extensions import db
from .models import (
    ShopBarcodeIdentifier, ShopProduct, ShopProductVariant, ShopStockMovement,
    ShopSaleItem,
)
from .services.audit import audit
from .services.barcode import (
    generate_internal_barcode, is_generated_barcode, register_generated_barcode,
)


def _rows():
    rows = []
    for product in ShopProduct.query.order_by(ShopProduct.id).all():
        rows.append(('product', product, product.barcode))
        for variant in product.variants:
            rows.append(('variant', variant, variant.barcode))
    return rows


def _in_use(kind, row):
    if kind == 'variant':
        return bool(ShopStockMovement.query.filter_by(variant_id=row.id).first()
                    or ShopSaleItem.query.filter_by(variant_id=row.id).first())
    return bool(ShopStockMovement.query.filter_by(
                    product_id=row.id, variant_id=None).first()
                or ShopSaleItem.query.filter_by(
                    product_id=row.id, variant_id=None).first())


@click.command('shop-barcode-audit')
@click.option('--json', 'as_json', is_flag=True, help='Machine-readable output.')
@click.option('--repair-generated', is_flag=True,
              help='Give duplicate generated codes a fresh code (audited).')
@with_appcontext
def shop_barcode_audit(as_json, repair_generated):
    """Report (and optionally repair) duplicate / missing shop barcodes."""
    by_code = {}
    for kind, row, code in _rows():
        if code:
            by_code.setdefault(code, []).append((kind, row))

    generated_dupes = {code: owners for code, owners in by_code.items()
                       if len(owners) > 1 and is_generated_barcode(code)}
    external_dupes = {code: owners for code, owners in by_code.items()
                      if len(owners) > 1 and not is_generated_barcode(code)}
    missing = [(kind, row) for kind, row, code in _rows()
               if not code and (
                   row.is_active if kind == 'variant'
                   else row.status == 'active')]

    repaired = []
    if repair_generated:
        for code, owners in generated_dupes.items():
            for kind, row in owners[1:]:
                if _in_use(kind, row):
                    continue
                previous = row.barcode
                new_code = generate_internal_barcode()
                row.barcode = new_code
                row.barcode_format = 'CODE_128'
                row.barcode_type = 'internal'
                db.session.add(ShopBarcodeIdentifier(
                    barcode=new_code, barcode_format='CODE_128',
                    barcode_type='internal',
                    product_id=row.id if kind == 'product' else row.product_id,
                    variant_id=None if kind == 'product' else row.id,
                    source='reconciliation'))
                audit('shop_barcode_reconciled',
                      'shop_product' if kind == 'product'
                      else 'shop_product_variant', row.id,
                      previous_value={'barcode': previous},
                      new_value={'barcode': new_code,
                                 'reason': 'duplicate_generated_barcode'})
                repaired.append({'kind': kind, 'id': row.id,
                                 'previous': previous, 'barcode': new_code})
        db.session.commit()

    report = {
        'generated_duplicates': {
            code: [{'kind': kind, 'id': row.id, 'sku': row.sku,
                    'name': row.name if kind == 'variant'
                    else row.name} for kind, row in owners]
            for code, owners in generated_dupes.items()},
        'shared_external_codes': {
            code: [{'kind': kind, 'id': row.id, 'sku': row.sku}
                   for kind, row in owners]
            for code, owners in external_dupes.items()},
        'missing_barcodes': [
            {'kind': kind, 'id': row.id, 'sku': row.sku,
             'name': row.name} for kind, row in missing],
        'repaired': repaired,
    }
    if as_json:
        click.echo(json.dumps(report, indent=2, default=str))
        return
    click.echo(f'Generated-code collisions : {len(report["generated_duplicates"])}')
    click.echo(f'Shared external codes     : {len(report["shared_external_codes"])}')
    click.echo(f'Active rows without code  : {len(report["missing_barcodes"])}')
    for code, owners in report['generated_duplicates'].items():
        click.echo(f'  COLLISION {code}: ' + ', '.join(
            f'{o["kind"]} {o["sku"]}' for o in owners))
    for item in report['missing_barcodes']:
        click.echo(f'  MISSING   {item["kind"]} {item["sku"]} — {item["name"]}')
    if repair_generated:
        click.echo(f'Repaired                  : {len(repaired)}')
        for item in repaired:
            click.echo(f'  {item["kind"]} {item["id"]}: '
                       f'{item["previous"]} → {item["barcode"]}')


def register_cli(app):
    app.cli.add_command(shop_barcode_audit)
