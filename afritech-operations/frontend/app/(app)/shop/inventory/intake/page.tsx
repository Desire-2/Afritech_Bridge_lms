'use client';

import { useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { api, can, fmtMoney } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useFetch } from '@/lib/use-fetch';
import { P } from '@/lib/permissions';
import { isNewlyAdded } from '@/lib/recent';
import { PageHeader, Loading, ErrorAlert, EmptyState, SelectAllCheckbox } from '@/components/ui';
import { Field, TextInput, SelectInput, TextArea } from '@/components/form';

type Variation = {
  product_id: number;
  product: string;
  category_id: number | null;
  category: string | null;
  brand_id: number | null;
  brand: string | null;
  variant_id: number | null;
  variant: string | null;
  name: string;
  sku: string;
  barcode: string | null;
  attribute_text?: string;
  on_hand: number;
  created_at?: string | null;
};

type LineState = { quantity: string; unit_cost: string };

type PreviewLine = {
  product_id: number;
  product: string;
  variant_id: number | null;
  variant: string | null;
  sku: string;
  barcode: string | null;
  barcode_action: 'reuse' | 'generate' | 'assign';
  quantity: number;
  unit_cost: number;
  line_cost: number;
  stock_before: number;
  new_product?: boolean;
};

const keyOf = (row: Variation) => `${row.product_id}:${row.variant_id ?? 0}`;

const STEPS = [
  { n: 1, label: 'Choose models & variations' },
  { n: 2, label: 'Quantities & cost' },
  { n: 3, label: 'Review & post' },
];

export default function BulkStockIntakePage() {
  const { user } = useAuth();
  const canReceive = can(user, P.shopInventoryReceive);
  const canSeeCost = can(user, P.shopPricingView) || can(user, P.shopPricingManage);

  const [step, setStep] = useState(1);
  const [branchId, setBranchId] = useState('');
  const [supplierId, setSupplierId] = useState('');
  const [notes, setNotes] = useState('');
  const [q, setQ] = useState('');
  const [order, setOrder] = useState<'created' | 'name'>('created');
  const [category, setCategory] = useState('');
  const [brand, setBrand] = useState('');
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [lines, setLines] = useState<Record<string, LineState>>({});
  const [branches, setBranches] = useState<{ id: number; name: string }[]>([]);
  const [suppliers, setSuppliers] = useState<{ id: number; company_name: string }[]>([]);
  const [preview, setPreview] = useState<any | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [posting, setPosting] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<any | null>(null);
  const [newItems, setNewItems] = useState<any[]>([]);
  const [hierarchy, setHierarchy] = useState<{
    categories: any[]; types: any[]; brands: any[]; models: any[];
  }>({ categories: [], types: [], brands: [], models: [] });
  const [draft, setDraft] = useState<any>({
    name: '', category_id: '', product_type_id: '', brand_id: '',
    device_model_id: '', selling_price: '', barcode: '', variant_name: 'Standard',
    quantity: '1', unit_cost: '',
  });

  const { data, error: loadError, loading, reload } = useFetch<any>(
    canReceive ? '/api/shop/barcode-labels' : '',
    [q, order],
    { q: q || undefined, order },
  );
  const rows: Variation[] = data?.items || [];

  useEffect(() => {
    if (!canReceive) return;
    (async () => {
      try {
        const d: any = await api('/api/employees/branches');
        setBranches((d.branches || []).map((b: any) => ({ id: b.id, name: b.name })));
      } catch {
        try {
          const d: any = await api('/api/shop/inventory/balances', { params: { per_page: 100 } });
          const seen = new Map<number, string>();
          (d.items || []).forEach((b: any) => {
            if (b.branch_id && !seen.has(b.branch_id)) seen.set(b.branch_id, b.branch);
          });
          setBranches(Array.from(seen, ([id, name]) => ({ id, name })));
        } catch { setBranches([]); }
      }
      try {
        const d: any = await api('/api/shop/suppliers', { params: { per_page: 100, active: 'true' } });
        setSuppliers(d.items || []);
      } catch { setSuppliers([]); }
      try {
        const [c, t, b, m]: any[] = await Promise.all([
          api('/api/shop/categories'),
          api('/api/shop/product-types'),
          api('/api/shop/brands'),
          api('/api/shop/device-models'),
        ]);
        setHierarchy({
          categories: c.items || [], types: t.items || [],
          brands: b.items || [], models: m.items || [],
        });
      } catch { /* the new-model panel stays hidden without options */ }
    })();
  }, [canReceive]);

  // Products can be created in the catalogue (or another intake tab) while
  // this picker is open. Refresh when the operator comes back to the page so
  // the new product is selectable without a manual reload.
  useEffect(() => {
    if (!canReceive) return;
    const refresh = () => reload();
    const onVisible = () => { if (!document.hidden) refresh(); };
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [canReceive, reload]);

  const categories = useMemo(() => {
    const map = new Map<string, string>();
    rows.forEach((r) => { if (r.category) map.set(String(r.category_id), r.category); });
    return Array.from(map, ([id, name]) => ({ id, name })).sort((a, b) => a.name.localeCompare(b.name));
  }, [rows]);
  const brands = useMemo(() => {
    const map = new Map<string, string>();
    rows.forEach((r) => { if (r.brand) map.set(String(r.brand_id), r.brand); });
    return Array.from(map, ([id, name]) => ({ id, name })).sort((a, b) => a.name.localeCompare(b.name));
  }, [rows]);

  const filtered = rows.filter((r) =>
    (!category || String(r.category_id) === category)
    && (!brand || String(r.brand_id) === brand));
  const chosen = rows.filter((r) => selected[keyOf(r)]);
  const selectedCount = chosen.length;
  const shownSelectedCount = filtered.filter((r) => selected[keyOf(r)]).length;
  const allShownSelected = filtered.length > 0 && shownSelectedCount === filtered.length;
  const someShownSelected = shownSelectedCount > 0 && !allShownSelected;
  const hasFilters = !!(q || category || brand);

  function toggle(row: Variation) {
    setSelected((s) => {
      const next = { ...s };
      const key = keyOf(row);
      if (next[key]) delete next[key];
      else next[key] = true;
      return next;
    });
    setLines((current) => current[keyOf(row)] ? current : {
      ...current,
      [keyOf(row)]: { quantity: '1', unit_cost: canSeeCost ? '' : '0' },
    });
  }

  /** Select or clear a set of variations in one action (header, filters, product group). */
  function selectRows(targets: Variation[], value: boolean) {
    if (!targets.length) return;
    setSelected((current) => {
      const next = { ...current };
      targets.forEach((row) => {
        const key = keyOf(row);
        if (value) next[key] = true;
        else delete next[key];
      });
      return next;
    });
    if (value) {
      setLines((current) => {
        const next = { ...current };
        targets.forEach((row) => {
          const key = keyOf(row);
          if (!next[key]) next[key] = { quantity: '1', unit_cost: canSeeCost ? '' : '0' };
        });
        return next;
      });
    }
  }

  function clearSelection() {
    setSelected({});
    setLines({});
    setError('');
  }

  function clearFilters() {
    setQ('');
    setCategory('');
    setBrand('');
  }

  function setLine(key: string, patch: Partial<LineState>) {
    setLines((current) => ({ ...current, [key]: { ...current[key], ...patch } }));
  }

  function fillAll(field: 'quantity' | 'unit_cost', value: string) {
    const next: Record<string, LineState> = {};
    chosen.forEach((row) => {
      const key = keyOf(row);
      next[key] = { ...(lines[key] || { quantity: '1', unit_cost: '' }), [field]: value };
    });
    setLines((current) => ({ ...current, ...next }));
  }

  const stepTwo = chosen.map((row) => {
    const state = lines[keyOf(row)] || { quantity: '1', unit_cost: '' };
    return { row, state, quantity: Number(state.quantity || 0), cost: Number(state.unit_cost || 0) };
  });
  const newTotals = newItems.map((row) => ({
    row, quantity: Number(row.quantity || 0), cost: Number(row.unit_cost || 0),
  }));
  const units = stepTwo.reduce((sum, l) => sum + (l.quantity > 0 ? l.quantity : 0), 0)
    + newTotals.reduce((sum, l) => sum + (l.quantity > 0 ? l.quantity : 0), 0);
  const total = stepTwo.reduce((sum, l) => sum + Math.max(0, l.quantity) * (l.cost || 0), 0)
    + newTotals.reduce((sum, l) => sum + Math.max(0, l.quantity) * (l.cost || 0), 0);
  const lineCount = chosen.length + newItems.length;

  function itemsPayload() {
    const existing = chosen.map((row) => {
      const state = lines[keyOf(row)] || { quantity: '1', unit_cost: '' };
      return {
        product_id: row.product_id,
        variant_id: row.variant_id || undefined,
        quantity: Number(state.quantity || 0),
        ...(state.unit_cost !== '' ? { unit_cost: Number(state.unit_cost) } : {}),
      };
    });
    const created = newItems.map((row) => ({
      new_product: {
        name: row.name,
        category_id: row.category_id ? Number(row.category_id) : null,
        product_type_id: Number(row.product_type_id),
        brand_id: row.brand_id ? Number(row.brand_id) : null,
        device_model_id: Number(row.device_model_id),
        selling_price: Number(row.selling_price),
        purchase_cost: row.unit_cost !== '' ? Number(row.unit_cost) : undefined,
        barcode: row.barcode || undefined,
        variant: { name: row.variant_name || 'Standard' },
      },
      quantity: Number(row.quantity || 0),
      ...(row.unit_cost !== '' ? { unit_cost: Number(row.unit_cost) } : {}),
    }));
    return [...existing, ...created];
  }

  async function goReview() {
    if (!branchId) { setError('Choose the branch receiving the stock.'); return; }
    if (!lineCount) { setError('Select at least one variation or add a new model.'); return; }
    if (stepTwo.some((l) => !(l.quantity > 0))
        || newTotals.some((l) => !(l.quantity > 0))) {
      setError('Every selected line needs a quantity greater than zero.');
      return;
    }
    setError('');
    setStep(3);
    setPreviewing(true);
    setPreview(null);
    try {
      const d: any = await api('/api/shop/inventory/intakes/preview', {
        method: 'POST',
        body: { branch_id: Number(branchId), items: itemsPayload() },
      });
      setPreview(d);
    } catch (err: any) {
      setError(err.message || 'The receipt could not be reviewed.');
    } finally {
      setPreviewing(false);
    }
  }

  async function post() {
    setPosting(true);
    setError('');
    try {
      const d: any = await api('/api/shop/inventory/intakes', {
        method: 'POST',
        body: {
          branch_id: Number(branchId),
          supplier_id: supplierId ? Number(supplierId) : undefined,
          notes: notes || undefined,
          items: itemsPayload(),
        },
      });
      setResult(d.intake);
      setStep(4);
      // The receipt may have created products, variation identities and
      // barcodes. Refresh the picker immediately so "Receive another box"
      // starts from the real catalogue instead of a stale list.
      reload();
    } catch (err: any) {
      setError(err.message || 'The receipt could not be posted.');
    } finally {
      setPosting(false);
    }
  }

  function reset() {
    setSelected({});
    setLines({});
    setNewItems([]);
    setPreview(null);
    setResult(null);
    setNotes('');
    setStep(1);
    setError('');
    reload();
  }

  function addNewItem() {
    if (!draft.name.trim()) { setError('Give the new product a name.'); return; }
    if (!draft.product_type_id || !draft.device_model_id) {
      setError('Choose a product type and device model for the new product.'); return;
    }
    if (!(Number(draft.quantity) > 0)) { setError('The new line needs a quantity.'); return; }
    if (draft.selling_price === '') {
      setError('The new variation needs its own selling price.'); return;
    }
    setNewItems((rows) => [...rows, { ...draft, key: `new-${Date.now()}` }]);
    setDraft({
      name: '', category_id: draft.category_id, product_type_id: '',
      brand_id: draft.brand_id, device_model_id: '', selling_price: '',
      barcode: '', variant_name: 'Standard', quantity: '1', unit_cost: '',
    });
    setError('');
  }

  if (!canReceive) {
    return <ErrorAlert message="You need stock receiving permission to use guided intake." />;
  }

  return (
    <>
      <PageHeader
        title="Guided bulk stock intake"
        subtitle="Pick the models and variations, enter quantities, review, then post one auditable receipt."
        eyebrow="Shop · Inventory"
        actions={
          <div className="d-flex gap-2">
            <Link className="btn btn-outline-secondary btn-sm" href="/shop/inventory">
              <i className="bi bi-stack me-1" /> Inventory
            </Link>
            <Link className="btn btn-outline-secondary btn-sm" href="/shop/labels">
              <i className="bi bi-upc-scan me-1" /> Print labels
            </Link>
          </div>
        }
      />

      <div className="card mb-3">
        <div className="card-body py-3">
          <div className="d-flex flex-wrap gap-3 align-items-center">
            {STEPS.map((s, index) => (
              <div className="d-flex align-items-center gap-2" key={s.n}>
                <span
                  className={`badge rounded-pill ${step === s.n ? 'bg-primary' : step > s.n ? 'bg-success' : 'bg-secondary-subtle text-secondary'}`}
                  style={{ width: 26, height: 26, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' }}
                >
                  {step > s.n ? '✓' : s.n}
                </span>
                <span className={`small ${step === s.n ? 'fw-semibold' : 'text-muted'}`}>{s.label}</span>
                {index < STEPS.length - 1 && <i className="bi bi-chevron-right text-muted small" />}
              </div>
            ))}
            <div className="ms-auto d-flex gap-3" role="status" aria-live="polite" aria-atomic="true">
              <span className="small text-muted">Selected <b className="text-body">{lineCount}</b></span>
              <span className="small text-muted">Units <b className="text-body">{units}</b></span>
              {canSeeCost && <span className="small text-muted">Cost <b className="text-body">{fmtMoney(total)}</b></span>}
            </div>
          </div>
        </div>
      </div>

      {error && <div className="alert alert-danger py-2">{error}</div>}
      {loadError && <ErrorAlert message={loadError} />}

      {step === 1 && (
        <div className="row g-3">
          <div className="col-lg-4">
            <div className="card h-100">
              <div className="card-header fw-semibold">Receipt details</div>
              <div className="card-body">
                <Field label="Receiving branch" required>
                  <SelectInput value={branchId} onChange={(e) => setBranchId(e.target.value)}>
                    <option value="">Choose branch…</option>
                    {branches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                  </SelectInput>
                </Field>
                <Field label="Supplier (optional)">
                  <SelectInput value={supplierId} onChange={(e) => setSupplierId(e.target.value)}>
                    <option value="">No supplier / mixed box</option>
                    {suppliers.map((s) => <option key={s.id} value={s.id}>{s.company_name}</option>)}
                  </SelectInput>
                </Field>
                <Field label="Notes">
                  <TextArea rows={3} value={notes} onChange={(e) => setNotes(e.target.value)}
                    placeholder="Delivery note number, condition, anything the next person should know…" />
                </Field>
                <div className="alert alert-light border small py-2 mb-0">
                  Receipts are all-or-nothing. Every line is posted through the stock ledger, and
                  existing barcodes are reused — never regenerated on restock.
                </div>
              </div>
            </div>
          </div>

          <div className="col-lg-8">
            <div className="card">
              <div className="card-header d-flex flex-wrap gap-2 justify-content-between align-items-center">
                <div>
                  <div className="fw-semibold">Products & variations</div>
                  <div className="small text-muted">Choose the exact variations in this box. Selection stays as you filter.</div>
                </div>
                <span className="badge border bg-primary-subtle text-primary">{selectedCount} selected</span>
              </div>
              <div className="card-body">
                <div className="d-flex flex-wrap align-items-center gap-2 mb-2">
                  <label className="visually-hidden" htmlFor="intake-search">Search products, SKU or barcode</label>
                  <input
                    id="intake-search"
                    className="form-control form-control-sm"
                    style={{ maxWidth: 260 }}
                    placeholder="Search product, SKU or barcode…"
                    value={q}
                    onChange={(e) => setQ(e.target.value)}
                  />
                  <label className="visually-hidden" htmlFor="intake-sort">Sort variations</label>
                  <select id="intake-sort" className="form-select form-select-sm" style={{ maxWidth: 170 }} value={order} onChange={(e) => setOrder(e.target.value as 'created' | 'name')}>
                    <option value="created">Newest added first</option>
                    <option value="name">Name (A–Z)</option>
                  </select>
                  <label className="visually-hidden" htmlFor="intake-category">Filter by category</label>
                  <select id="intake-category" className="form-select form-select-sm" style={{ maxWidth: 180 }} value={category} onChange={(e) => setCategory(e.target.value)}>
                    <option value="">All categories</option>
                    {categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select>
                  <label className="visually-hidden" htmlFor="intake-brand">Filter by brand</label>
                  <select id="intake-brand" className="form-select form-select-sm" style={{ maxWidth: 160 }} value={brand} onChange={(e) => setBrand(e.target.value)}>
                    <option value="">All brands</option>
                    {brands.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                  </select>
                  <button type="button" className="btn btn-sm btn-outline-primary"
                    disabled={!filtered.length || allShownSelected}
                    onClick={() => selectRows(filtered, true)}>
                    <i className="bi bi-check2-square me-1" aria-hidden="true" />Select shown ({filtered.length})
                  </button>
                  <button type="button" className="btn btn-sm btn-outline-secondary"
                    disabled={!selectedCount}
                    onClick={clearSelection}>
                    Clear selection
                  </button>
                </div>

                <div className="d-flex flex-wrap align-items-center gap-2 mb-2 small text-muted">
                  <span>Showing <b className="text-body">{filtered.length}</b> of <b className="text-body">{rows.length}</b> variations</span>
                  {hasFilters && (
                    <div className="d-flex flex-wrap gap-1">
                      {q && (
                        <span className="badge border bg-secondary-subtle text-secondary">
                          “{q}”
                          <button type="button" className="btn-close btn-close-sm ms-1" aria-label="Clear search filter" onClick={() => setQ('')} />
                        </span>
                      )}
                      {category && (
                        <span className="badge border bg-secondary-subtle text-secondary">
                          {categories.find((c) => c.id === category)?.name || 'Category'}
                          <button type="button" className="btn-close btn-close-sm ms-1" aria-label="Clear category filter" onClick={() => setCategory('')} />
                        </span>
                      )}
                      {brand && (
                        <span className="badge border bg-secondary-subtle text-secondary">
                          {brands.find((b) => b.id === brand)?.name || 'Brand'}
                          <button type="button" className="btn-close btn-close-sm ms-1" aria-label="Clear brand filter" onClick={() => setBrand('')} />
                        </span>
                      )}
                      <button type="button" className="btn btn-link btn-sm p-0" onClick={clearFilters}>Clear all filters</button>
                    </div>
                  )}
                </div>

                {loading ? <Loading label="Loading catalogue…" /> : filtered.length === 0 ? (
                  <EmptyState message="No variations match" hint="Try another search, category or brand." />
                ) : (
                  <div className="table-responsive table-sticky-head" style={{ maxHeight: 520 }}>
                    <table className="table table-sm align-middle mb-0 selectable-table">
                      <thead>
                        <tr>
                          <th scope="col" className="select-col">
                            <SelectAllCheckbox
                              id="intake-select-all"
                              label={allShownSelected ? 'Clear all shown variations' : 'Select all shown variations'}
                              checked={allShownSelected}
                              indeterminate={someShownSelected}
                              disabled={!filtered.length}
                              onChange={(e) => selectRows(filtered, e.target.checked)}
                            />
                          </th>
                          <th scope="col">Product / variation</th>
                          <th scope="col">Category</th>
                          <th scope="col">SKU</th>
                          <th scope="col">Barcode</th>
                          <th scope="col" className="text-end">On hand</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filtered.map((row, index) => {
                          const key = keyOf(row);
                          const sameProduct = filtered.filter((r) => r.product_id === row.product_id);
                          const isFirstOfProduct = filtered.findIndex((r) => r.product_id === row.product_id) === index;
                          const moreForProduct = sameProduct.filter((r) => !selected[keyOf(r)]);
                          return (
                            <tr key={key} className={selected[key] ? 'is-selected' : ''}>
                              <td className="select-col">
                                <input type="checkbox" className="form-check-input"
                                  checked={!!selected[key]}
                                  aria-label={`Select ${row.product}${row.variant ? ` ${row.variant}` : ''}`}
                                  onChange={() => toggle(row)} />
                              </td>
                              <td>
                                <button type="button" className="btn btn-link p-0 text-start text-decoration-none"
                                  aria-pressed={!!selected[key]}
                                  onClick={() => toggle(row)}>
                                  <span className="fw-semibold">{row.product}</span>
                                  {isNewlyAdded(row.created_at) && (
                                    <span className="badge border bg-info-subtle text-info ms-1" title="Added in the last 7 days">New</span>
                                  )}
                                  {row.variant && <span className="small text-muted d-block">{row.variant}</span>}
                                  {row.attribute_text && <span className="small text-muted d-block">{row.attribute_text}</span>}
                                </button>
                                {isFirstOfProduct && sameProduct.length > 1 && moreForProduct.length > 0 && (
                                  <button type="button" className="btn btn-link btn-sm p-0 ms-2 small"
                                    onClick={() => selectRows(moreForProduct, true)}>
                                    + select {moreForProduct.length} more variation{moreForProduct.length === 1 ? '' : 's'}
                                  </button>
                                )}
                              </td>
                              <td className="small text-muted">{row.category || '—'}</td>
                              <td className="font-monospace small">{row.sku}</td>
                              <td className="font-monospace small">
                                {row.barcode || <span className="small text-muted">generated on post</span>}
                              </td>
                              <td className="text-end">{row.on_hand}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
              <div className="card-footer d-flex flex-wrap justify-content-between align-items-center gap-2">
                <span className="small text-muted" role="status" aria-live="polite" aria-atomic="true">
                  {lineCount} variation{lineCount === 1 ? '' : 's'} selected
                  {selectedCount > shownSelectedCount && ` · ${selectedCount - shownSelectedCount} outside the current filter`}
                </span>
                <button type="button" className="btn btn-primary" disabled={!lineCount}
                  onClick={() => { setError(''); setStep(2); }}>
                  Continue to quantities <i className="bi bi-arrow-right ms-1" aria-hidden="true" />
                </button>
              </div>
            </div>

            <div className="card mt-3">
              <div className="card-header fw-semibold">Receive a model that is not in the catalogue</div>
              <div className="card-body">
                <p className="small text-muted">
                  Search the catalogue above first — use this only when the product type, brand and
                  device model genuinely do not exist yet. Receiving creates the product, one
                  variation, its SKU and its barcode in the same transaction.
                </p>
                <div className="row g-2">
                  <div className="col-md-6">
                    <Field label="Product name" required>
                      <TextInput value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
                    </Field>
                  </div>
                  <div className="col-md-6">
                    <Field label="Category">
                      <SelectInput value={draft.category_id} onChange={(e) => setDraft({ ...draft, category_id: e.target.value })}>
                        <option value="">None</option>
                        {hierarchy.categories.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
                      </SelectInput>
                    </Field>
                  </div>
                  <div className="col-md-6">
                    <Field label="Product type" required>
                      <SelectInput value={draft.product_type_id} onChange={(e) => setDraft({ ...draft, product_type_id: e.target.value })} required>
                        <option value="">Choose a type…</option>
                        {hierarchy.types
                          .filter((t) => !draft.category_id || !t.category_id || String(t.category_id) === draft.category_id)
                          .map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                      </SelectInput>
                    </Field>
                  </div>
                  <div className="col-md-6">
                    <Field label="Brand">
                      <SelectInput value={draft.brand_id} onChange={(e) => setDraft({ ...draft, brand_id: e.target.value, device_model_id: '' })}>
                        <option value="">None</option>
                        {hierarchy.brands.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                      </SelectInput>
                    </Field>
                  </div>
                  <div className="col-md-6">
                    <Field label="Device model" required>
                      <SelectInput value={draft.device_model_id} onChange={(e) => setDraft({ ...draft, device_model_id: e.target.value })} required>
                        <option value="">Choose a model…</option>
                        {hierarchy.models
                          .filter((m) => !draft.brand_id || String(m.brand_id) === draft.brand_id)
                          .map((m) => <option key={m.id} value={m.id}>{m.brand ? `${m.brand} · ${m.name}` : m.name}</option>)}
                      </SelectInput>
                    </Field>
                  </div>
                  <div className="col-md-6">
                    <Field label="Variation name">
                      <TextInput value={draft.variant_name} onChange={(e) => setDraft({ ...draft, variant_name: e.target.value })} placeholder="Standard" />
                    </Field>
                  </div>
                  <div className="col-md-4">
                    <Field label="Selling price (RWF)" required>
                      <TextInput type="number" min="0" step="0.01" required value={draft.selling_price} onChange={(e) => setDraft({ ...draft, selling_price: e.target.value })} />
                    </Field>
                  </div>
                  <div className="col-md-4">
                    <Field label="Barcode" hint="Leave blank to generate one">
                      <TextInput value={draft.barcode} onChange={(e) => setDraft({ ...draft, barcode: e.target.value })} />
                    </Field>
                  </div>
                  <div className="col-md-2">
                    <Field label="Quantity" required>
                      <TextInput type="number" min="1" required value={draft.quantity} onChange={(e) => setDraft({ ...draft, quantity: e.target.value })} />
                    </Field>
                  </div>
                  {canSeeCost && (
                    <div className="col-md-2">
                      <Field label="Unit cost">
                        <TextInput type="number" min="0" step="0.01" value={draft.unit_cost} onChange={(e) => setDraft({ ...draft, unit_cost: e.target.value })} />
                      </Field>
                    </div>
                  )}
                </div>
                <button type="button" className="btn btn-outline-primary btn-sm" onClick={addNewItem}>
                  <i className="bi bi-plus-lg me-1" /> Add new model to this receipt
                </button>
                {newItems.length > 0 && (
                  <ul className="list-group list-group-flush mt-3">
                    {newItems.map((row, index) => (
                      <li className="list-group-item d-flex justify-content-between align-items-center px-0" key={row.key}>
                        <span>
                          <span className="fw-semibold">{row.name}</span>
                          <span className="small text-muted d-block">
                            {row.variant_name} · {row.quantity} unit(s) · {fmtMoney(row.selling_price)} selling
                          </span>
                        </span>
                        <button type="button" className="btn btn-sm btn-outline-danger" aria-label={`Remove ${row.name}`}
                          onClick={() => setNewItems((rows) => rows.filter((_, i) => i !== index))}>
                          <i className="bi bi-x-lg" />
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {step === 2 && (
        <div className="card">
          <div className="card-header d-flex flex-wrap gap-2 justify-content-between align-items-center">
            <div className="fw-semibold">Quantities received</div>
            <div className="d-flex gap-2 align-items-center">
              <span className="small text-muted">Fill all:</span>
              <input className="form-control form-control-sm" style={{ width: 80 }} type="number" min={1}
                placeholder="Qty" onChange={(e) => fillAll('quantity', e.target.value)} />
              {canSeeCost && (
                <input className="form-control form-control-sm" style={{ width: 110 }} type="number" min={0}
                  placeholder="Unit cost" onChange={(e) => fillAll('unit_cost', e.target.value)} />
              )}
            </div>
          </div>
          <div className="card-body">
            <div className="table-responsive">
              <table className="table align-middle">
                <thead className="table-light">
                  <tr>
                    <th scope="col">Product / variation</th>
                    <th scope="col">SKU / barcode</th>
                    <th style={{ width: 130 }}>Quantity</th>
                    {canSeeCost && <th style={{ width: 150 }}>Unit cost</th>}
                    {canSeeCost && <th scope="col" className="text-end">Line cost</th>}
                  </tr>
                </thead>
                <tbody>
                  {stepTwo.map(({ row, state, quantity, cost }) => {
                    const key = keyOf(row);
                    return (
                      <tr key={key}>
                        <td>
                          <div className="fw-semibold">{row.product}</div>
                          {row.variant && <div className="small text-muted">{row.variant}</div>}
                        </td>
                        <td className="small">
                          <div className="font-monospace">{row.sku}</div>
                          <div className="text-muted font-monospace">{row.barcode || 'new code on save'}</div>
                        </td>
                        <td>
                          <input type="number" min={1} className="form-control form-control-sm"
                            value={state.quantity}
                            onChange={(e) => setLine(key, { quantity: e.target.value })} />
                        </td>
                        {canSeeCost && (
                          <td>
                            <input type="number" min={0} className="form-control form-control-sm"
                              value={state.unit_cost}
                              placeholder="Catalogue cost"
                              onChange={(e) => setLine(key, { unit_cost: e.target.value })} />
                          </td>
                        )}
                        {canSeeCost && (
                          <td className="text-end">
                            {Math.max(0, quantity) > 0 && cost > 0 ? fmtMoney(quantity * cost) : '—'}
                          </td>
                        )}
                      </tr>
                    );
                  })}
                </tbody>
                <tfoot>
                  <tr>
                    <th scope="col" colSpan={canSeeCost ? 3 : 2} className="text-end">Total</th>
                    <th scope="col" className="text-end">{units} unit(s)</th>
                    {canSeeCost && <th scope="col" className="text-end">{fmtMoney(total)}</th>}
                  </tr>
                </tfoot>
              </table>
              {newItems.length > 0 && (
                <div className="alert alert-light border mt-3 mb-0">
                  <div className="fw-semibold small mb-2">New models to create with this receipt</div>
                  <ul className="mb-0 small">
                    {newItems.map((row) => (
                      <li key={row.key}>
                        {row.name} — {row.variant_name}: {row.quantity} unit(s)
                        {row.selling_price !== '' ? ` · ${fmtMoney(row.selling_price)} selling` : ''}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </div>
          <div className="card-footer d-flex justify-content-between">
            <button type="button" className="btn btn-outline-secondary" onClick={() => setStep(1)}>
              <i className="bi bi-arrow-left me-1" /> Back
            </button>
            <button type="button" className="btn btn-primary" onClick={goReview}>
              Review receipt <i className="bi bi-arrow-right ms-1" />
            </button>
          </div>
        </div>
      )}

      {step === 3 && (
        <div className="row g-3">
          <div className="col-lg-8">
            <div className="card">
              <div className="card-header fw-semibold">Review — nothing has been posted yet</div>
              <div className="card-body">
                {previewing ? <Loading label="Resolving lines…" /> : preview ? (
                  <div className="table-responsive">
                    <table className="table table-sm align-middle">
                      <thead className="table-light">
                        <tr>
                          <th scope="col">Product / variation</th>
                          <th scope="col">Identifier</th>
                          <th scope="col">Barcode</th>
                          <th scope="col" className="text-end">Stock before</th>
                          <th scope="col" className="text-end">Receiving</th>
                          {canSeeCost && <th scope="col" className="text-end">Unit cost</th>}
                          {canSeeCost && <th scope="col" className="text-end">Line</th>}
                        </tr>
                      </thead>
                      <tbody>
                        {preview.items.map((line: PreviewLine, index: number) => (
                          <tr key={`${line.product_id ?? 'new'}:${line.variant_id ?? 0}:${index}`}>
                            <td>
                              <div className="fw-semibold">{line.product}</div>
                              {line.variant && <div className="small text-muted">{line.variant}</div>}
                              {(line as any).new_product && <span className="badge bg-info-subtle text-info">new product</span>}
                            </td>
                            <td className="font-monospace small">{line.sku || 'assigned on post'}</td>
                            <td className="small">
                              <div className="font-monospace">{line.barcode || '—'}</div>
                              <span className={`badge ${line.barcode_action === 'reuse' ? 'bg-success-subtle text-success' : 'bg-warning-subtle text-warning'}`}>
                                {line.barcode_action === 'reuse' ? 'reuse existing'
                                  : line.barcode_action === 'assign' ? 'use supplied code'
                                  : 'generate on post'}
                              </span>
                            </td>
                            <td className="text-end">{line.stock_before}</td>
                            <td className="text-end fw-semibold">+{line.quantity}</td>
                            {canSeeCost && <td className="text-end">{fmtMoney(line.unit_cost)}</td>}
                            {canSeeCost && <td className="text-end">{fmtMoney(line.line_cost)}</td>}
                          </tr>
                        ))}
                      </tbody>
                      <tfoot>
                        <tr>
                          <th scope="col" colSpan={3} className="text-end">Total</th>
                          <th />
                          <th scope="col" className="text-end">{preview.units}</th>
                          {canSeeCost && <th />}
                          {canSeeCost && <th scope="col" className="text-end">{fmtMoney(preview.total_cost)}</th>}
                        </tr>
                      </tfoot>
                    </table>
                  </div>
                ) : <EmptyState message="Nothing to review yet" />}
              </div>
              <div className="card-footer d-flex justify-content-between">
                <button type="button" className="btn btn-outline-secondary" onClick={() => setStep(2)}>
                  <i className="bi bi-arrow-left me-1" /> Back
                </button>
                <button type="button" className="btn btn-success" disabled={!preview || posting} onClick={post}>
                  {posting ? 'Posting…' : <>Post receipt <i className="bi bi-check2-circle ms-1" /></>}
                </button>
              </div>
            </div>
          </div>
          <div className="col-lg-4">
            <div className="card">
              <div className="card-header fw-semibold">Receipt summary</div>
              <div className="card-body small">
                <div className="d-flex justify-content-between mb-1"><span className="text-muted">Branch</span><b>{preview?.branch || branches.find((b) => String(b.id) === branchId)?.name || '—'}</b></div>
                <div className="d-flex justify-content-between mb-1"><span className="text-muted">Supplier</span><b>{suppliers.find((s) => String(s.id) === supplierId)?.company_name || 'Mixed / none'}</b></div>
                <div className="d-flex justify-content-between mb-1"><span className="text-muted">Lines</span><b>{preview?.line_count ?? lineCount}</b></div>
                <div className="d-flex justify-content-between mb-1"><span className="text-muted">Units</span><b>{preview?.units ?? units}</b></div>
                {canSeeCost && <div className="d-flex justify-content-between"><span className="text-muted">Total cost</span><b>{fmtMoney(preview?.total_cost ?? total)}</b></div>}
                {notes && <div className="mt-2 pt-2 border-top"><span className="text-muted">Notes:</span> {notes}</div>}
              </div>
            </div>
            <div className="alert alert-light border small mt-3 mb-0">
              Posting writes purchase movements and the intake document in one transaction. If any
              line fails, none of the stock changes.
            </div>
          </div>
        </div>
      )}

      {step === 4 && result && (
        <div className="card">
          <div className="card-body text-center py-5">
            <div className="display-5 text-success mb-2"><i className="bi bi-check2-circle" /></div>
            <h2 className="h4">Receipt {result.intake_number} posted</h2>
            <p className="text-muted">
              {result.units} unit(s) across {result.item_count} line(s)
              {result.total_cost !== undefined ? ` · ${fmtMoney(result.total_cost)}` : ''}
            </p>
            <div className="d-flex justify-content-center gap-2 mt-3">
              <button type="button" className="btn btn-outline-secondary" onClick={reset}>
                Receive another box
              </button>
              <Link className="btn btn-primary" href="/shop/labels">
                <i className="bi bi-printer me-1" /> Print labels for this receipt
              </Link>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
