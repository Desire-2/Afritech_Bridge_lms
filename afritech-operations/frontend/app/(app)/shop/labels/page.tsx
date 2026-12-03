'use client';

import { useMemo, useState } from 'react';
import Link from 'next/link';
import { api, can } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useFetch } from '@/lib/use-fetch';
import { P } from '@/lib/permissions';
import { PageHeader, Loading, ErrorAlert, EmptyState } from '@/components/ui';
import { Field, TextInput, SelectInput } from '@/components/form';
import { barcodeSvg } from '@/lib/barcode-render';

type LabelRow = {
  product_id: number;
  product: string;
  variant_id: number | null;
  variant: string | null;
  name: string;
  sku: string;
  barcode: string | null;
  barcode_format?: string | null;
  barcode_type?: string | null;
  attributes?: Record<string, any>;
  attribute_text?: string;
  copies: number;
  on_hand: number;
  has_variants: boolean;
};

type Printable = LabelRow & { copies: number };

const GTIN_PRINTABLE = ['EAN_13', 'UPC_A'];

function printFormat(row: Printable): string {
  const stored = String(row.barcode_format || '').toUpperCase();
  if (row.barcode_type !== 'internal' && GTIN_PRINTABLE.includes(stored)) return stored;
  return 'CODE_128';
}

function keyOf(row: LabelRow) {
  return `${row.product_id}:${row.variant_id ?? 0}`;
}

function labelSvg(row: Printable) {
  if (!row.barcode) return '';
  try {
    return barcodeSvg(row.barcode, printFormat(row), {
      moduleWidth: 1.15, height: 38, quietZone: 8,
    });
  } catch {
    return '';
  }
}

export default function BarcodeLabelsPage() {
  const { user } = useAuth();
  const canView = can(user, P.shopProductsView) || can(user, P.shopInventoryView);
  const canEdit = can(user, P.shopProductsEdit) || can(user, P.shopProductsCreate);

  const [q, setQ] = useState('');
  const [mode, setMode] = useState<'variation' | 'unit' | 'custom'>('variation');
  const [copies, setCopies] = useState(1);
  const [columns, setColumns] = useState(3);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [customCopies, setCustomCopies] = useState<Record<string, number>>({});
  const [labels, setLabels] = useState<Printable[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [missing, setMissing] = useState<any[]>([]);

  const { data, error: loadError, loading, reload } = useFetch<any>(
    canView ? '/api/shop/barcode-labels' : '',
    [q],
    { q: q || undefined },
  );
  const rows: LabelRow[] = data?.items || [];
  const chosen = rows.filter((row) => selected[keyOf(row)]);
  const withCode = rows.filter((row) => row.barcode).length;

  const totalLabels = useMemo(
    () => labels?.reduce((sum, row) => sum + row.copies, 0) || 0,
    [labels],
  );

  function toggle(row: LabelRow) {
    setSelected((current) => ({ ...current, [keyOf(row)]: !current[keyOf(row)] }));
  }

  function selectAll(value: boolean) {
    const next: Record<string, boolean> = {};
    rows.forEach((row) => {
      if (value && !row.barcode) return;
      next[keyOf(row)] = value;
    });
    setSelected(next);
  }

  async function preview() {
    setBusy(true);
    setError('');
    setMissing([]);
    try {
      const items = chosen.map((row) => ({
        product_id: row.product_id,
        variant_id: row.variant_id || undefined,
        copies: mode === 'custom'
          ? Math.max(1, Number(customCopies[keyOf(row)] || copies))
          : undefined,
      }));
      const res: any = await api('/api/shop/barcode-labels', {
        method: 'POST',
        body: { items, mode, generate_missing: canEdit },
      });
      setLabels(res.labels || []);
    } catch (err: any) {
      if (err?.data?.code === 'barcode_missing') setMissing(err.data.missing || []);
      setError(err.message || 'The labels could not be prepared.');
      setLabels(null);
    } finally {
      setBusy(false);
    }
  }

  if (!canView) {
    return <ErrorAlert message="You do not have permission to print shop labels." />;
  }

  return (
    <>
      <style>{`
        .atb-label-sheet { background: #fff; color: #0B1C3A; }
        .atb-label {
          border: 1px dashed #c9d2e0; border-radius: 6px; padding: 6px 8px;
          break-inside: avoid; page-break-inside: avoid; min-height: 28mm;
          display: flex; flex-direction: column; gap: 1px;
        }
        .atb-label-brand { display:flex; justify-content:space-between; align-items:baseline;
          font-size: 6.5pt; letter-spacing: .06em; text-transform: uppercase;
          color:#0B1C3A; border-bottom: 1px solid #3ECFB2; padding-bottom: 1px; }
        .atb-label-brand b { color:#0B1C3A; }
        .atb-label-brand span { color:#F07C2E; font-weight:700; }
        .atb-label-name { font-size: 7.5pt; font-weight: 700; line-height: 1.1; }
        .atb-label-meta { font-size: 6.2pt; color:#4a5a75; line-height:1.15; }
        .atb-label-bars { margin: 1px 0 0; }
        .atb-label-code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
          font-size: 7.4pt; letter-spacing: .04em; text-align:center; color:#0B1C3A; }
        @media print {
          @page { size: A4; margin: 8mm; }
          body { background:#fff !important; }
          .no-print, .page-header, .mini-nav, .sidebar, .sidebar-backdrop,
          .app-header { display:none !important; }
          .workspace-shell, .main-area, .main-content {
            display:block !important; margin:0 !important; padding:0 !important;
          }
          .atb-label-sheet { border: 0 !important; padding: 0 !important; gap: 3mm !important; }
          .atb-label { border-color: #d7dde8; }
        }
      `}</style>

      <PageHeader
        title="Barcode labels"
        subtitle="One document for every selected variation — A4, Code 128 by default, reprint any time."
        eyebrow="Shop · Labelling"
        actions={
          <div className="d-flex gap-2">
            <Link className="btn btn-outline-secondary btn-sm" href="/shop/inventory/intake">
              <i className="bi bi-box-arrow-in-down me-1" /> Bulk stock intake
            </Link>
            <Link className="btn btn-outline-secondary btn-sm" href="/shop/catalog">
              <i className="bi bi-box-seam me-1" /> Catalogue
            </Link>
          </div>
        }
      />

      {loadError && <ErrorAlert message={loadError} />}
      {error && (
        <div className="alert alert-danger py-2">
          <div className="fw-semibold">{error}</div>
          {!!missing.length && (
            <div className="small mt-1">
              Give these variations a code in the catalogue first:{' '}
              {missing.map((m) => m.sku).join(', ')}
            </div>
          )}
        </div>
      )}

      <div className="row g-3 no-print">
        <div className="col-xl-7">
          <div className="card">
            <div className="card-header d-flex flex-wrap gap-2 align-items-center justify-content-between">
              <div className="fw-semibold">Choose variations</div>
              <div className="d-flex gap-2">
                <button type="button" className="btn btn-sm btn-outline-secondary" onClick={() => selectAll(true)}>
                  Select all with code
                </button>
                <button type="button" className="btn btn-sm btn-outline-secondary" onClick={() => selectAll(false)}>
                  Clear
                </button>
              </div>
            </div>
            <div className="card-body">
              <div className="d-flex flex-wrap gap-2 mb-3">
                <input
                  className="form-control form-control-sm"
                  style={{ maxWidth: 320 }}
                  placeholder="Search product, SKU or barcode…"
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                />
                <span className="badge bg-info-subtle text-info border border-info-subtle">{withCode} with codes</span>
                <span className="badge bg-secondary-subtle text-secondary border border-secondary-subtle">{chosen.length} selected</span>
              </div>

              {loading ? (
                <Loading label="Loading variations…" />
              ) : rows.length === 0 ? (
                <EmptyState message="No sellable variations" hint="Create products in the catalogue first." />
              ) : (
                <div className="table-responsive" style={{ maxHeight: 430 }}>
                  <table className="table table-sm align-middle mb-0">
                    <thead className="table-light" style={{ position: 'sticky', top: 0 }}>
                      <tr>
                        <th style={{ width: 34 }} />
                        <th>Product / variation</th>
                        <th>SKU</th>
                        <th>Barcode</th>
                        <th className="text-end">On hand</th>
                        {mode === 'custom' && <th style={{ width: 92 }}>Copies</th>}
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((row) => {
                        const key = keyOf(row);
                        return (
                          <tr key={key}>
                            <td>
                              <input
                                type="checkbox"
                                className="form-check-input"
                                checked={!!selected[key]}
                                disabled={!row.barcode}
                                onChange={() => toggle(row)}
                              />
                            </td>
                            <td>
                              <div className="fw-semibold">{row.product}</div>
                              {row.variant && <div className="small text-muted">{row.variant}</div>}
                              {row.attribute_text && (
                                <div className="small text-muted">{row.attribute_text}</div>
                              )}
                            </td>
                            <td className="font-monospace small">{row.sku}</td>
                            <td className="font-monospace small">
                              {row.barcode || <span className="text-danger">missing</span>}
                            </td>
                            <td className="text-end">{row.on_hand}</td>
                            {mode === 'custom' && (
                              <td>
                                <input
                                  type="number"
                                  min={1}
                                  max={200}
                                  className="form-control form-control-sm"
                                  value={customCopies[key] ?? copies}
                                  onChange={(e) => setCustomCopies((c) => ({
                                    ...c, [key]: Math.max(1, Math.min(200, Number(e.target.value) || 1)),
                                  }))}
                                />
                              </td>
                            )}
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        </div>

        <div className="col-xl-5">
          <div className="card">
            <div className="card-header fw-semibold">Label sheet setup</div>
            <div className="card-body">
              <div className="row g-3">
                <div className="col-sm-7">
                  <Field label="What to print">
                    <SelectInput value={mode} onChange={(e) => setMode(e.target.value as any)}>
                      <option value="variation">One label per variation</option>
                      <option value="unit">One label per unit on hand</option>
                      <option value="custom">Custom copies per variation</option>
                    </SelectInput>
                  </Field>
                </div>
                <div className="col-sm-5">
                  <Field label="Labels per row">
                    <SelectInput value={columns} onChange={(e) => setColumns(Number(e.target.value))}>
                      <option value={2}>2 (large)</option>
                      <option value={3}>3 (standard)</option>
                      <option value={4}>4 (compact)</option>
                    </SelectInput>
                  </Field>
                </div>
              </div>
              {mode === 'custom' && (
                <div style={{ maxWidth: 160 }}>
                  <Field label="Default copies" hint="Each row can override this.">
                    <TextInput
                      type="number" min={1} max={200} value={copies}
                      onChange={(e) => setCopies(Math.max(1, Math.min(200, Number(e.target.value) || 1)))}
                    />
                  </Field>
                </div>
              )}
              <div className="alert alert-light border small py-2">
                Internal codes print as Code 128. Manufacturer EAN-13/UPC-A labels keep their
                original retail symbology. Nothing is regenerated on a reprint.
              </div>
              <button
                type="button"
                className="btn btn-primary w-100"
                disabled={!chosen.length || busy}
                onClick={preview}
              >
                {busy ? 'Preparing…' : `Build sheet${chosen.length ? ` (${chosen.length})` : ''}`}
              </button>
            </div>
          </div>
        </div>
      </div>

      {labels && (
        <div className="mt-4">
          <div className="d-flex flex-wrap justify-content-between align-items-center gap-2 mb-2 no-print">
            <div>
              <span className="fw-semibold">{totalLabels} label(s)</span>
              <span className="text-muted small ms-2">
                A4 · {columns} per row · {labels.length} variation(s)
              </span>
            </div>
            <div className="d-flex gap-2">
              <button
                type="button"
                className="btn btn-outline-secondary btn-sm"
                onClick={() => { setLabels(null); setMissing([]); setError(''); }}
              >
                Close preview
              </button>
              <button type="button" className="btn btn-primary btn-sm" onClick={() => window.print()}>
                <i className="bi bi-printer me-1" /> Print sheet
              </button>
            </div>
          </div>

          <div
            className="atb-label-sheet border rounded p-3"
            style={{
              display: 'grid',
              gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
              gap: '4mm',
            }}
          >
            {labels.flatMap((row) =>
              Array.from({ length: row.copies }).map((_, copy) => (
                <div className="atb-label" key={`${keyOf(row)}-${copy}`}>
                  <div className="atb-label-brand">
                    <b>AFRITECH BRIDGE</b>
                    <span>SHOP</span>
                  </div>
                  <div className="atb-label-name">{row.name}</div>
                  {row.attribute_text && <div className="atb-label-meta">{row.attribute_text}</div>}
                  <div className="atb-label-meta">SKU {row.sku}</div>
                  <div className="atb-label-bars" dangerouslySetInnerHTML={{ __html: labelSvg(row) }} />
                  <div className="atb-label-code">{row.barcode}</div>
                </div>
              )),
            )}
          </div>
        </div>
      )}
    </>
  );
}
