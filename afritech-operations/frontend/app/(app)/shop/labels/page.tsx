'use client';

import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { api, can } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useFetch } from '@/lib/use-fetch';
import { P } from '@/lib/permissions';
import { isNewlyAdded } from '@/lib/recent';
import { PageHeader, Loading, ErrorAlert, EmptyState, SelectAllCheckbox } from '@/components/ui';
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
  created_at?: string | null;
};

type Printable = LabelRow & { copies: number };

const GTIN_PRINTABLE = ['EAN_13', 'UPC_A'];
/** Mirrors the per-row and per-sheet limits in the label API. */
const MAX_COPIES = 500;
const MAX_LABELS = 500;

function clampCopies(value: number, minimum = 1): number {
  if (!Number.isFinite(value)) return minimum;
  return Math.max(minimum, Math.min(MAX_COPIES, Math.floor(value)));
}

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
  // The API only mints missing codes for products.edit; products.create is
  // not enough, so a create-only user must still be able to print existing
  // codes without the whole request failing with 403.
  const canGenerate = can(user, P.shopProductsEdit);

  const [q, setQ] = useState('');
  const [order, setOrder] = useState<'created' | 'name'>('created');
  const [codeOnly, setCodeOnly] = useState(false);
  const [mode, setMode] = useState<'variation' | 'unit' | 'custom'>('variation');
  const [copies, setCopies] = useState(1);
  const [columns, setColumns] = useState(3);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  /** Per-row label counts keyed like the selection. Raw text so a count can
   * be cleared and retyped without the field snapping back mid-edit. */
  const [customCopies, setCustomCopies] = useState<Record<string, string>>({});
  const [labels, setLabels] = useState<Printable[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [missing, setMissing] = useState<any[]>([]);

  const { data, error: loadError, loading, reload } = useFetch<any>(
    canView ? '/api/shop/barcode-labels' : '',
    [q, order],
    { q: q || undefined, order },
  );
  const rows: LabelRow[] = data?.items || [];

  // Stock received in another tab can mint a product or variation while this
  // picker is open. Refresh when the operator comes back so the newest row is
  // already at the top instead of needing a manual browser reload.
  useEffect(() => {
    if (!canView) return;
    const refresh = () => reload();
    const onVisible = () => { if (!document.hidden) refresh(); };
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [canView, reload]);

  const withCode = rows.filter((row) => row.barcode).length;
  const visibleRows = codeOnly ? rows.filter((row) => !!row.barcode) : rows;
  const chosen = rows.filter((row) => selected[keyOf(row)]);
  const chosenWithCode = chosen.filter((row) => row.barcode);
  const selectableRows = visibleRows.filter((row) => !!row.barcode);
  const selectedVisibleCount = selectableRows.filter((row) => selected[keyOf(row)]).length;
  const allVisibleSelected = selectableRows.length > 0 && selectedVisibleCount === selectableRows.length;
  const someVisibleSelected = selectedVisibleCount > 0 && !allVisibleSelected;

  const totalLabels = useMemo(
    () => labels?.reduce((sum, row) => sum + row.copies, 0) || 0,
    [labels],
  );

  /** Default quantity for a row when the operator has not overridden it. */
  function defaultCopies(row: LabelRow): number {
    if (mode === 'unit') {
      return Math.min(MAX_COPIES, Math.max(0, Number(row.on_hand) || 0));
    }
    if (mode === 'custom') return clampCopies(copies);
    return 1;
  }

  function parseCount(raw: string | undefined): number | null {
    if (raw === undefined || raw.trim() === '') return null;
    const value = Number(raw);
    if (!Number.isFinite(value)) return null;
    return Math.floor(value);
  }

  /** What will actually be asked for: explicit row count or the mode default. */
  function effectiveCopies(row: LabelRow): number {
    const parsed = parseCount(customCopies[keyOf(row)]);
    if (parsed === null) return defaultCopies(row);
    return clampCopies(parsed);
  }

  function displayCopies(row: LabelRow): string {
    const raw = customCopies[keyOf(row)];
    return raw !== undefined ? raw : String(defaultCopies(row));
  }

  const estimatedLabels = chosenWithCode.reduce((sum, row) => sum + effectiveCopies(row), 0);
  const overLimit = estimatedLabels > MAX_LABELS;
  const hasOverrides = Object.keys(customCopies).length > 0;
  const nothingToPrint = chosenWithCode.length > 0 && estimatedLabels === 0;

  /** Counts, selection or quantity changes make an already built sheet stale. */
  function invalidatePreview() {
    setLabels(null);
    setMissing([]);
    setError('');
  }

  function changeMode(next: 'variation' | 'unit' | 'custom') {
    setMode(next);
    // Per-row counts are explicit operator choices, so they survive a change
    // of default basis; rows without one follow the new default.
    invalidatePreview();
  }

  function setLineCount(row: LabelRow, raw: string) {
    if (raw !== '' && !/^\d+$/.test(raw)) return;
    setCustomCopies((current) => ({ ...current, [keyOf(row)]: raw }));
    invalidatePreview();
  }

  function commitLineCount(row: LabelRow) {
    setCustomCopies((current) => {
      const key = keyOf(row);
      const raw = current[key];
      if (raw === undefined) return current;
      const next = { ...current };
      if (raw.trim() === '') {
        delete next[key]; // fall back to the mode default
        return next;
      }
      next[key] = String(clampCopies(Number(raw)));
      return next;
    });
  }

  function resetCounts() {
    setCustomCopies({});
    invalidatePreview();
  }

  function toggle(row: LabelRow) {
    if (!row.barcode) return;
    setSelected((current) => {
      const next = { ...current };
      const key = keyOf(row);
      if (next[key]) delete next[key];
      else next[key] = true;
      return next;
    });
    invalidatePreview();
  }

  function selectRows(targets: LabelRow[], value: boolean) {
    setSelected((current) => {
      const next = { ...current };
      targets.forEach((row) => {
        if (!row.barcode) return;
        const key = keyOf(row);
        if (value) next[key] = true;
        else delete next[key];
      });
      return next;
    });
    invalidatePreview();
  }

  function clearSelection() {
    setSelected({});
    invalidatePreview();
  }

  async function preview() {
    setBusy(true);
    setError('');
    setMissing([]);
    try {
      const items = chosen.map((row) => {
        const override = parseCount(customCopies[keyOf(row)]);
        const item: any = {
          product_id: row.product_id,
          variant_id: row.variant_id || undefined,
        };
        // Custom mode needs a count on every line. In the other modes the
        // backend supplies the default (1 per variation / on-hand units),
        // except where the operator overrode that row.
        if (mode === 'custom') item.copies = effectiveCopies(row);
        else if (override !== null) item.copies = clampCopies(override);
        return item;
      });
      const res: any = await api('/api/shop/barcode-labels', {
        method: 'POST',
        body: { items, mode, generate_missing: canGenerate },
      });
      const nextLabels = res.labels || [];
      if (!nextLabels.length) {
        setError(
          mode === 'unit'
            ? 'No labels to print. The selected variations currently have zero stock — set a Labels count for the rows you want to print, or switch the default quantity.'
            : 'No labels to print. Set a Labels count above 0 for at least one selected variation.',
        );
        setLabels(null);
        return;
      }
      setLabels(nextLabels);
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
              <div>
                <div className="fw-semibold">Choose variations</div>
                <div className="small text-muted">Select the variations to include on this label sheet.</div>
              </div>
              <div className="d-flex align-items-center gap-2 flex-wrap">
                <span className="badge border bg-secondary-subtle text-secondary">{withCode} with codes</span>
                <span className="badge border bg-primary-subtle text-primary" role="status" aria-live="polite" aria-atomic="true">
                  {chosenWithCode.length} selected
                </span>
                {!!chosenWithCode.length && (
                  <span className={`badge border ${overLimit
                    ? 'bg-danger-subtle text-danger border-danger-subtle'
                    : 'bg-success-subtle text-success border-success-subtle'}`}>
                    {estimatedLabels} label{estimatedLabels === 1 ? '' : 's'}
                  </span>
                )}
              </div>
            </div>
            <div className="card-body">
              <div className="d-flex flex-wrap align-items-center gap-2 mb-2">
                <label className="visually-hidden" htmlFor="labels-search">Search products, SKU or barcode</label>
                <input
                  id="labels-search"
                  className="form-control form-control-sm"
                  style={{ maxWidth: 320 }}
                  placeholder="Search product, SKU or barcode…"
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                />
                <label className="visually-hidden" htmlFor="labels-sort">Sort variations</label>
                <select
                  id="labels-sort"
                  className="form-select form-select-sm"
                  style={{ maxWidth: 170 }}
                  value={order}
                  onChange={(e) => setOrder(e.target.value as 'created' | 'name')}
                >
                  <option value="created">Newest added first</option>
                  <option value="name">Name (A–Z)</option>
                </select>
                <div className="form-check form-switch mb-0">
                  <input
                    id="labels-code-only"
                    className="form-check-input"
                    type="checkbox"
                    checked={codeOnly}
                    onChange={(e) => setCodeOnly(e.target.checked)}
                  />
                  <label className="form-check-label small text-muted" htmlFor="labels-code-only">Show only with code</label>
                </div>
                <button
                  type="button"
                  className="btn btn-sm btn-outline-primary"
                  disabled={!selectableRows.length || allVisibleSelected}
                  onClick={() => selectRows(selectableRows, true)}
                >
                  <i className="bi bi-check2-square me-1" aria-hidden="true" />
                  Select shown ({selectableRows.length})
                </button>
                <button type="button" className="btn btn-sm btn-outline-secondary" disabled={!chosen.length} onClick={clearSelection}>
                  Clear
                </button>
                {hasOverrides && (
                  <button type="button" className="btn btn-sm btn-outline-secondary" onClick={resetCounts}>
                    <i className="bi bi-arrow-counterclockwise me-1" aria-hidden="true" />
                    Reset counts
                  </button>
                )}
              </div>
              <div className="small text-muted mb-2">
                Showing <b className="text-body">{visibleRows.length}</b> of <b className="text-body">{rows.length}</b> variations.
                {rows.length > withCode && (
                  <span> {rows.length - withCode} missing a code can be fixed in the catalogue.</span>
                )}
                <span className="d-block">
                  Select a variation, then change its <b className="text-body">Labels</b> count to print a custom quantity for that product.
                </span>
              </div>
              {overLimit && (
                <div className="alert alert-warning py-2 small mb-2" role="alert">
                  A single sheet can hold {MAX_LABELS} labels — reduce the counts below
                  (currently {estimatedLabels}).
                </div>
              )}

              {loading ? (
                <Loading label="Loading variations…" />
              ) : rows.length === 0 ? (
                <EmptyState message="No sellable variations" hint="Create products in the catalogue first." />
              ) : visibleRows.length === 0 ? (
                <EmptyState message="No variations with a code" hint="Turn off “Show only with code” or add barcodes in the catalogue." />
              ) : (
                <div className="table-responsive table-sticky-head" style={{ maxHeight: 430 }}>
                  <table className="table table-sm align-middle mb-0 selectable-table">
                    <thead>
                      <tr>
                        <th scope="col" className="select-col">
                          <SelectAllCheckbox
                            id="labels-select-all"
                            label={allVisibleSelected ? 'Clear all shown variations' : 'Select all shown variations with a code'}
                            checked={allVisibleSelected}
                            indeterminate={someVisibleSelected}
                            disabled={!selectableRows.length}
                            onChange={(e) => selectRows(selectableRows, e.target.checked)}
                          />
                        </th>
                        <th scope="col">Product / variation</th>
                        <th scope="col">SKU</th>
                        <th scope="col">Barcode</th>
                        <th scope="col" className="text-end">On hand</th>
                        <th scope="col" className="text-end" style={{ width: 104 }}>Labels</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleRows.map((row) => {
                        const key = keyOf(row);
                        const hasCode = !!row.barcode;
                        return (
                          <tr key={key} className={`${selected[key] ? 'is-selected' : ''} ${!hasCode ? 'row-muted' : ''}`}>
                            <td className="select-col">
                              <input
                                type="checkbox"
                                className="form-check-input"
                                checked={!!selected[key]}
                                disabled={!hasCode}
                                aria-label={`Select ${row.product}${row.variant ? ` ${row.variant}` : ''}`}
                                onChange={() => toggle(row)}
                              />
                            </td>
                            <td>
                              {hasCode ? (
                                <button
                                  type="button"
                                  className="btn btn-link p-0 text-start text-decoration-none"
                                  aria-pressed={!!selected[key]}
                                  onClick={() => toggle(row)}
                                >
                                  <span className="fw-semibold">{row.product}</span>
                                  {isNewlyAdded(row.created_at) && (
                                    <span className="badge border bg-info-subtle text-info ms-1" title="Added in the last 7 days">New</span>
                                  )}
                                  {row.variant && <span className="small text-muted d-block">{row.variant}</span>}
                                  {row.attribute_text && <span className="small text-muted d-block">{row.attribute_text}</span>}
                                </button>
                              ) : (
                                <>
                                  <div className="fw-semibold">
                                    {row.product}
                                    {isNewlyAdded(row.created_at) && (
                                      <span className="badge border bg-info-subtle text-info ms-1" title="Added in the last 7 days">New</span>
                                    )}
                                  </div>
                                  {row.variant && <div className="small text-muted">{row.variant}</div>}
                                  {row.attribute_text && <div className="small text-muted">{row.attribute_text}</div>}
                                </>
                              )}
                            </td>
                            <td className="font-monospace small">{row.sku}</td>
                            <td className="font-monospace small">
                              {row.barcode || <span className="badge border bg-warning-subtle text-warning">Missing code</span>}
                            </td>
                            <td className="text-end">{row.on_hand}</td>
                            <td className="text-end">
                              <input
                                type="number"
                                inputMode="numeric"
                                min={1}
                                max={MAX_COPIES}
                                step={1}
                                className="form-control form-control-sm label-copies-input ms-auto"
                                value={displayCopies(row)}
                                disabled={!hasCode || !selected[key]}
                                aria-label={`Labels to print for ${row.name}`}
                                title={!hasCode
                                  ? 'Add a barcode before printing this variation'
                                  : !selected[key]
                                    ? 'Select this variation to set its label count'
                                    : 'Labels to print for this variation'}
                                onChange={(e) => setLineCount(row, e.target.value)}
                                onBlur={() => commitLineCount(row)}
                              />
                            </td>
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
                  <Field label="Default quantity">
                    <SelectInput value={mode} onChange={(e) => changeMode(e.target.value as any)}>
                      <option value="variation">1 label per variation</option>
                      <option value="unit">1 per unit on hand (all branches)</option>
                      <option value="custom">Fixed number</option>
                    </SelectInput>
                  </Field>
                  <div className="form-text">
                    The <b>Labels</b> column overrides the default for any selected variation.
                    On-hand quantities count every branch, matching the catalogue total.
                  </div>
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
                <div style={{ maxWidth: 180 }}>
                  <Field label="Default labels per variation" hint="Each selected row can override this.">
                    <TextInput
                      type="number" min={1} max={MAX_COPIES} value={copies}
                      onChange={(e) => {
                        setCopies(clampCopies(Number(e.target.value) || 1));
                        invalidatePreview();
                      }}
                    />
                  </Field>
                </div>
              )}
              <div className="alert alert-light border small py-2">
                Internal codes print as Code 128. Manufacturer EAN-13/UPC-A labels keep their
                original retail symbology. Nothing is regenerated on a reprint.
              </div>
              {nothingToPrint && (
                <div className="alert alert-warning py-2 small mb-2" role="alert">
                  {mode === 'unit'
                    ? 'These selected variations currently have zero stock. Set a Labels count for any row you still want to print, or switch the default quantity.'
                    : 'Set a Labels count above 0 for at least one selected variation.'}
                </div>
              )}
              <button
                type="button"
                className="btn btn-primary w-100"
                disabled={!chosen.length || busy || overLimit || nothingToPrint}
                onClick={preview}
              >
                {busy
                  ? 'Preparing…'
                  : chosenWithCode.length
                    ? `Build sheet · ${estimatedLabels} label${estimatedLabels === 1 ? '' : 's'}`
                    : `Build sheet${chosen.length ? ` (${chosen.length})` : ''}`}
              </button>
            </div>
          </div>
        </div>
      </div>

      {labels && labels.length > 0 && (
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
