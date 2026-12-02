'use client';

import { useState } from 'react';
import { useFetch, todayIso, yearAgoIso } from '@/lib/use-fetch';
import { api, fmtMoney, fmtDate, can, isSuperAdmin } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { PageHeader, Loading, ErrorAlert, EmptyState, Pagination, Badge, Modal } from '@/components/ui';
import { Field, TextInput, SelectInput, TextArea, DateRange } from '@/components/form';

function payerLabel(value?: string | null) {
  if (value === 'agent') return 'Service agent';
  if (value === 'company') return 'Afritech Bridge';
  return 'Not recorded';
}

export default function ExpensesPage() {
  const { user } = useAuth();
  const canApprove = can(user, 'expenses.approve');
  const canCreate = can(user, 'expenses.create');
  const canCorrectReviewed = canApprove && isSuperAdmin(user);
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState('');
  const [start, setStart] = useState(yearAgoIso());
  const [end, setEnd] = useState(todayIso());
  const { data, error, loading, reload } = useFetch('/api/expenses', [page, status, start, end], { page, per_page: 20, status: status || undefined, start, end });
  const [open, setOpen] = useState(false);
  const [payments, setPayments] = useState<any[]>([]);
  const [categories] = useState(['internet', 'transport', 'supplies', 'equipment', 'rent', 'utilities', 'office', 'marketing', 'maintenance', 'other']);
  const [form, setForm] = useState<any>({ amount: '', category: 'supplies', description: '', expense_date: todayIso(), payment_method_id: '', paid_by: '', notes: '', receipt: null });
  const [busy, setBusy] = useState(false);
  const [error2, setError2] = useState('');
  const [reviewing, setReviewing] = useState<any | null>(null);
  const [reviewReason, setReviewReason] = useState('');
  const [reviewPaidBy, setReviewPaidBy] = useState('');
  const overrideReviewed = reviewing?.status === 'approved' || reviewing?.status === 'paid';

  const items = data?.items || [];

  async function openCreate() {
    if (!canCreate) return;
    setOpen(true);
    setError2('');
    const d: any = await api('/api/services/payment-methods').catch(() => ({ payment_methods: [] }));
    setPayments(d.payment_methods || []);
    setForm({ amount: '', category: 'supplies', description: '', expense_date: todayIso(), payment_method_id: '', paid_by: '', notes: '', receipt: null });
  }

  function set<K extends keyof typeof form>(key: K, value: any) { setForm((f: any) => ({ ...f, [key]: value })); }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!canCreate) return;
    if (!form.paid_by) {
      setError2('Choose who paid this expense.');
      return;
    }
    setBusy(true);
    setError2('');
    try {
      const fd = new FormData();
      fd.append('amount', String(form.amount));
      fd.append('category', form.category);
      fd.append('description', form.description);
      fd.append('expense_date', form.expense_date);
      fd.append('paid_by', form.paid_by);
      if (form.payment_method_id) fd.append('payment_method_id', String(form.payment_method_id));
      if (form.notes) fd.append('notes', form.notes);
      if (form.receipt) fd.append('receipt', form.receipt);
      await api('/api/expenses', { method: 'POST', formData: fd });
      setOpen(false);
      reload();
    } catch (err: any) {
      setError2(err.message);
    } finally {
      setBusy(false);
    }
  }

  function openReview(expense: any) {
    setError2('');
    setReviewReason('');
    setReviewPaidBy(expense.paid_by || '');
    setReviewing(expense);
  }

  async function approve(decision: string) {
    if (!canApprove || !reviewing) return;
    if (overrideReviewed && (!canCorrectReviewed || !reviewReason.trim())) {
      setError2('A reason is required to change an approved or paid expense.');
      return;
    }
    setBusy(true);
    setError2('');
    try {
      await api(`/api/expenses/${reviewing.id}/approve`, {
        method: 'POST',
        body: {
          decision,
          ...(reviewPaidBy ? { paid_by: reviewPaidBy } : {}),
          ...(overrideReviewed ? { reason: reviewReason.trim() } : {}),
        },
      });
      setReviewing(null);
      reload();
    } catch (err: any) {
      setError2(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="d-flex flex-column gap-3">
      <PageHeader
        eyebrow="Finance"
        title="Expenses"
        subtitle="Submit, review, and track business expenses with approval status visible to authorized roles."
        actions={canCreate ? <button className="btn btn-primary btn-sm" onClick={openCreate}><i className="bi bi-plus-circle me-1" aria-hidden="true" /> New expense</button> : undefined}
      />

      <div className="filter-bar">
        <div className="d-flex flex-wrap gap-2 align-items-end">
          <DateRange start={start} end={end} onStart={(v) => { setStart(v); setPage(1); }} onEnd={(v) => { setEnd(v); setPage(1); }} />
          <div>
            <label className="form-label" htmlFor="expense-status">Status</label>
            <select id="expense-status" className="form-select form-select-sm" style={{ width: 180 }} value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
              <option value="">All statuses</option>
              <option value="pending">Pending</option>
              <option value="approved">Approved</option>
              <option value="paid">Paid</option>
              <option value="rejected">Rejected</option>
            </select>
          </div>
          <div className="ms-auto small text-muted"><strong className="text-body">{data?.total ?? 0}</strong> records</div>
        </div>
      </div>

      {error2 && <ErrorAlert message={error2} onRetry={() => setError2('')} />}
      {error && <ErrorAlert message={error} onRetry={reload} />}

      <div className="data-table-wrap">
        <div className="data-table-toolbar">
          <div>
            <div className="panel-title">Expense records</div>
            <div className="panel-subtitle">Amounts and approvals are sourced from backend records.</div>
          </div>
        </div>
        {loading && <div className="p-3"><Loading /></div>}
        {!loading && !error && items.length === 0 && <div className="p-3"><EmptyState message="No expenses found" icon="bi-receipt-cutoff" /></div>}
        {!loading && !error && items.length > 0 && (
          <>
            <div className="table-responsive">
              <table className="table table-hover align-middle mb-0">
                <thead>
                  <tr><th>Date</th><th>Category</th><th>Description</th><th>Submitted by</th><th>Paid by / method</th><th className="text-end">Amount</th><th>Status</th><th className="text-end">Action</th></tr>
                </thead>
                <tbody>
                  {items.map((x: any) => (
                    <tr key={x.id}>
                      <td>{fmtDate(x.expense_date)}</td>
                      <td className="text-uppercase small fw-semibold">{x.category}</td>
                      <td style={{ minWidth: 220 }}>{x.description}</td>
                      <td className="small">{x.submitted_by_name || '—'}</td>
                      <td className="small">
                        <div className="fw-semibold">{payerLabel(x.paid_by)}</div>
                        <div className="text-muted">{x.payment_method || '—'}</div>
                      </td>
                      <td className="text-end money fw-semibold">{fmtMoney(x.amount)}</td>
                      <td><Badge status={x.status} /></td>
                      <td className="text-end">
                        {(x.status === 'pending' || ((x.status === 'approved' || x.status === 'paid') && canCorrectReviewed)) && canApprove ? (
                          <button className="btn btn-sm btn-outline-primary" onClick={() => openReview(x)}>
                            {x.status === 'pending' ? 'Review' : 'Correct'}
                          </button>
                        ) : <span className="text-muted small">—</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="p-3 border-top"><Pagination page={page} pages={data?.pages || 1} total={data?.total} onPage={setPage} /></div>
          </>
        )}
      </div>

      <Modal show={open} title="Record expense" onClose={() => setOpen(false)}
        footer={
          <>
            <button className="btn btn-outline-secondary" onClick={() => setOpen(false)}>Cancel</button>
            <button className="btn btn-primary" onClick={save} disabled={busy}>{busy ? 'Saving…' : 'Submit'}</button>
          </>
        }
      >
        {error2 && <div className="alert alert-danger py-2 small">{error2}</div>}
        <form onSubmit={save}>
          <div className="row">
            <div className="col-md-6">
              <Field label="Amount (RWF)" required>
                <TextInput type="number" step="0.01" min="0" value={form.amount} onChange={(e) => set('amount', e.target.value)} required />
              </Field>
            </div>
            <div className="col-md-6">
              <Field label="Category" required>
                <SelectInput value={form.category} onChange={(e) => set('category', e.target.value)} required>
                  {categories.map((c) => <option key={c} value={c}>{c}</option>)}
                </SelectInput>
              </Field>
            </div>
          </div>
          <Field label="Description" required><TextInput value={form.description} onChange={(e) => set('description', e.target.value)} required /></Field>
          <div className="row">
            <div className="col-md-4">
              <Field label="Expense date"><TextInput type="date" value={form.expense_date} onChange={(e) => set('expense_date', e.target.value)} /></Field>
            </div>
            <div className="col-md-4">
              <Field label="Payment method">
                <SelectInput value={form.payment_method_id} onChange={(e) => set('payment_method_id', e.target.value)}>
                  <option value="">Default</option>
                  {payments.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                </SelectInput>
              </Field>
            </div>
            <div className="col-md-4">
              <Field label="Paid by" required htmlFor="expense-paid-by">
                <SelectInput id="expense-paid-by" value={form.paid_by} onChange={(e) => set('paid_by', e.target.value)} required>
                  <option value="">Select who paid</option>
                  <option value="agent">Service agent</option>
                  <option value="company">Afritech Bridge</option>
                </SelectInput>
              </Field>
            </div>
          </div>
          <Field label="Receipt (image or PDF)">
            <input type="file" className="form-control" accept="image/*,.pdf" onChange={(e) => set('receipt', e.target.files?.[0] || null)} />
          </Field>
          <Field label="Notes"><TextArea value={form.notes} onChange={(e) => set('notes', e.target.value)} rows={2} /></Field>
        </form>
      </Modal>

      <Modal show={canApprove && !!reviewing} title={`${overrideReviewed ? 'Correct reviewed expense' : 'Review expense'} — ${fmtMoney(reviewing?.amount)}`} onClose={() => setReviewing(null)}
        footer={
          <>
            <button className="btn btn-outline-secondary" onClick={() => setReviewing(null)}>Close</button>
            {overrideReviewed ? (
              <>
                <button className="btn btn-outline-danger" disabled={busy || !reviewReason.trim()} onClick={() => approve('rejected')}>Reject</button>
                <button className="btn btn-success"
                  disabled={busy || !reviewReason.trim() || reviewPaidBy === (reviewing?.paid_by || '')}
                  onClick={() => approve(reviewing?.status === 'paid' ? 'paid' : 'approved')}>Save payer</button>
                {reviewing?.status === 'paid' ? (
                  <button className="btn btn-primary" disabled={busy || !reviewReason.trim()} onClick={() => approve('approved')}>Mark approved</button>
                ) : (
                  <button className="btn btn-primary" disabled={busy || !reviewReason.trim()} onClick={() => approve('paid')}>Mark paid</button>
                )}
              </>
            ) : (
              <>
                <button className="btn btn-outline-danger" disabled={busy} onClick={() => approve('rejected')}>Reject</button>
                <button className="btn btn-success" disabled={busy || !reviewPaidBy} onClick={() => approve('approved')}>Approve</button>
                <button className="btn btn-primary" disabled={busy || !reviewPaidBy} onClick={() => approve('paid')}>Approve & mark paid</button>
              </>
            )}
          </>
        }
      >
        {error2 && <div className="alert alert-danger py-2 small">{error2}</div>}
        <div className="alert alert-secondary small">
          <strong>{reviewing?.category?.toUpperCase()}</strong> — {reviewing?.description}<br />
          Submitted by {reviewing?.submitted_by_name || '—'} on {fmtDate(reviewing?.created_at)}<br />
          Paid by {payerLabel(reviewing?.paid_by)}<br />
          Note: {reviewing?.notes || '—'}
        </div>
        <Field label="Paid by" required htmlFor="expense-review-paid-by">
          <SelectInput id="expense-review-paid-by" value={reviewPaidBy} onChange={(e) => setReviewPaidBy(e.target.value)}>
            <option value="">Select who paid</option>
            <option value="agent">Service agent</option>
            <option value="company">Afritech Bridge</option>
          </SelectInput>
        </Field>
        {overrideReviewed && (
          <>
            <div className="alert alert-warning small">
              This expense is already approved or paid. A super admin can correct its status, but the reason is recorded in the audit trail.
            </div>
            <Field label="Reason for changing this expense" required htmlFor="expense-override-reason">
              <TextArea id="expense-override-reason" value={reviewReason} onChange={(e) => setReviewReason(e.target.value)} rows={3} maxLength={500} autoFocus />
            </Field>
          </>
        )}
        {reviewing?.receipt_path && (
          <a href={`/uploads/${reviewing.receipt_path.split('/').pop()}`} target="_blank" rel="noreferrer" className="small"><i className="bi bi-paperclip me-1" />View receipt</a>
        )}
      </Modal>
    </div>
  );
}