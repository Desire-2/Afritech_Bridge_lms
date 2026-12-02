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

function isReviewedStatus(status?: string | null) {
  return status === 'approved' || status === 'paid';
}

const FIELD_IDS: Record<string, string> = {
  amount: 'amount',
  category: 'category',
  description: 'description',
  expense_date: 'date',
  payment_method_id: 'payment-method',
  paid_by: 'paid-by',
  reason: 'reason',
  receipt: 'receipt',
};

function focusField(field: string | undefined, prefix: string) {
  if (!field || !FIELD_IDS[field]) return;
  document.getElementById(`${prefix}${FIELD_IDS[field]}`)?.focus();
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
  const [reviewMode, setReviewMode] = useState<'review' | 'request'>('review');
  const overrideReviewed = reviewing?.status === 'approved' || reviewing?.status === 'paid';
  const [editOpen, setEditOpen] = useState(false);
  const [editing, setEditing] = useState<any | null>(null);
  const [editForm, setEditForm] = useState<any>({
    amount: '', category: 'supplies', description: '', expense_date: todayIso(),
    payment_method_id: '', paid_by: '', notes: '', receipt: null,
  });

  const items = data?.items || [];

  function isSubmitterEditable(expense: any) {
    return canCreate && Number(expense.submitted_by) === Number(user?.id)
      && ['pending', 'correction_requested'].includes(expense.status);
  }

  function canReviewExpense(expense: any) {
    if (!canApprove) return false;
    if (['pending', 'rejected'].includes(expense.status)) return true;
    return isReviewedStatus(expense.status) && canCorrectReviewed;
  }

  function canRequestModification(expense: any) {
    if (!canApprove) return false;
    if (expense.status === 'pending') return true;
    return isReviewedStatus(expense.status) && canCorrectReviewed;
  }

  function showError(err: any, prefix: string, fallback: string) {
    setError2(err?.message || 'Request failed');
    focusField(err?.data?.field || fallback, prefix);
  }

  async function loadPaymentMethods() {
    const d: any = await api('/api/services/payment-methods').catch(() => ({ payment_methods: [] }));
    setPayments(d.payment_methods || []);
  }

  async function openCreate() {
    if (!canCreate) return;
    setOpen(true);
    setError2('');
    await loadPaymentMethods();
    setForm({ amount: '', category: 'supplies', description: '', expense_date: todayIso(), payment_method_id: '', paid_by: '', notes: '', receipt: null });
  }

  function set<K extends keyof typeof form>(key: K, value: any) { setForm((f: any) => ({ ...f, [key]: value })); }
  function setEdit<K extends keyof typeof editForm>(key: K, value: any) {
    setEditForm((f: any) => ({ ...f, [key]: value }));
  }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!canCreate) return;
    if (!form.paid_by) {
      setError2('Choose who paid this expense.');
      focusField('paid_by', 'expense-');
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
      showError(err, 'expense-', 'amount');
    } finally {
      setBusy(false);
    }
  }

  function openReview(expense: any, mode: 'review' | 'request' = 'review') {
    setError2('');
    setReviewReason('');
    setReviewPaidBy(expense.paid_by || '');
    setReviewMode(mode);
    setReviewing(expense);
  }

  async function approve(decision: string) {
    if (!canApprove || !reviewing) return;
    const needsReason = overrideReviewed || decision === 'correction_requested';
    if (needsReason && (!reviewReason.trim() || (overrideReviewed && !canCorrectReviewed))) {
      setError2(decision === 'correction_requested'
        ? 'A reason is required to request a modification.'
        : 'A reason is required to change an approved or paid expense.');
      focusField('reason', 'expense-review-');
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
          ...(reviewReason.trim() ? { reason: reviewReason.trim() } : {}),
        },
      });
      setReviewing(null);
      reload();
    } catch (err: any) {
      showError(err, 'expense-review-', needsReason ? 'reason' : 'paid_by');
    } finally {
      setBusy(false);
    }
  }

  async function openEdit(expense: any) {
    setError2('');
    await loadPaymentMethods();
    setEditing(expense);
    setEditForm({
      amount: expense.amount ?? '',
      category: expense.category || 'supplies',
      description: expense.description || '',
      expense_date: expense.expense_date || todayIso(),
      payment_method_id: expense.payment_method_id || '',
      paid_by: expense.paid_by || '',
      notes: expense.notes || '',
      receipt: null,
    });
    setEditOpen(true);
  }

  async function saveEdit(e: React.FormEvent) {
    e.preventDefault();
    if (!canCreate || !editing) return;
    if (!editForm.paid_by) {
      setError2('Choose who paid this expense.');
      focusField('paid_by', 'expense-edit-');
      return;
    }
    setBusy(true);
    setError2('');
    try {
      const fd = new FormData();
      fd.append('amount', String(editForm.amount));
      fd.append('category', editForm.category);
      fd.append('description', editForm.description);
      fd.append('expense_date', editForm.expense_date);
      fd.append('paid_by', editForm.paid_by);
      if (editForm.payment_method_id) fd.append('payment_method_id', String(editForm.payment_method_id));
      if (editForm.notes) fd.append('notes', editForm.notes);
      if (editForm.receipt) fd.append('receipt', editForm.receipt);
      await api(`/api/expenses/${editing.id}`, { method: 'PUT', formData: fd });
      setEditOpen(false);
      setEditing(null);
      reload();
    } catch (err: any) {
      showError(err, 'expense-edit-', 'amount');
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
              <option value="correction_requested">Modification requested</option>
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
                      <td style={{ minWidth: 220 }}>
                        {x.description}
                        {x.correction_note && (
                          <div className="small text-danger mt-1">
                            <i className="bi bi-exclamation-circle me-1" aria-hidden="true" />
                            Modification requested: {x.correction_note}
                          </div>
                        )}
                      </td>
                      <td className="small">{x.submitted_by_name || '—'}</td>
                      <td className="small">
                        <div className="fw-semibold">{payerLabel(x.paid_by)}</div>
                        <div className="text-muted">{x.payment_method || '—'}</div>
                      </td>
                      <td className="text-end money fw-semibold">{fmtMoney(x.amount)}</td>
                      <td><Badge status={x.status} /></td>
                      <td className="text-end">
                        <div className="d-flex flex-wrap justify-content-end gap-1">
                          {canReviewExpense(x) && (
                            <button className="btn btn-sm btn-outline-primary" onClick={() => openReview(x)}>
                              {isReviewedStatus(x.status) ? 'Correct' : 'Review'}
                            </button>
                          )}
                          {canRequestModification(x) && (
                            <button className="btn btn-sm btn-outline-warning" onClick={() => openReview(x, 'request')}>
                              Request modification
                            </button>
                          )}
                          {isSubmitterEditable(x) && (
                            <button className="btn btn-sm btn-outline-secondary" onClick={() => openEdit(x)}>
                              Edit
                            </button>
                          )}
                          {!canReviewExpense(x) && !canRequestModification(x) && !isSubmitterEditable(x) && (
                            <span className="text-muted small">—</span>
                          )}
                        </div>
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
              <Field label="Amount (RWF)" required htmlFor="expense-amount">
                <TextInput id="expense-amount" type="number" step="0.01" min="0" value={form.amount} onChange={(e) => set('amount', e.target.value)} required />
              </Field>
            </div>
            <div className="col-md-6">
              <Field label="Category" required htmlFor="expense-category">
                <SelectInput id="expense-category" value={form.category} onChange={(e) => set('category', e.target.value)} required>
                  {categories.map((c) => <option key={c} value={c}>{c}</option>)}
                </SelectInput>
              </Field>
            </div>
          </div>
          <Field label="Description" required htmlFor="expense-description">
            <TextInput id="expense-description" value={form.description} onChange={(e) => set('description', e.target.value)} required />
          </Field>
          <div className="row">
            <div className="col-md-4">
              <Field label="Expense date" htmlFor="expense-date">
                <TextInput id="expense-date" type="date" value={form.expense_date} onChange={(e) => set('expense_date', e.target.value)} />
              </Field>
            </div>
            <div className="col-md-4">
              <Field label="Payment method" htmlFor="expense-payment-method">
                <SelectInput id="expense-payment-method" value={form.payment_method_id} onChange={(e) => set('payment_method_id', e.target.value)}>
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
          <Field label="Receipt (image or PDF)" htmlFor="expense-receipt">
            <input id="expense-receipt" type="file" className="form-control" accept="image/*,.pdf" onChange={(e) => set('receipt', e.target.files?.[0] || null)} />
          </Field>
          <Field label="Notes"><TextArea value={form.notes} onChange={(e) => set('notes', e.target.value)} rows={2} /></Field>
        </form>
      </Modal>

      <Modal show={canApprove && !!reviewing} title={`${reviewMode === 'request' ? 'Request modification' : overrideReviewed ? 'Correct reviewed expense' : 'Review expense'} — ${fmtMoney(reviewing?.amount)}`} onClose={() => setReviewing(null)}
        footer={
          <>
            <button className="btn btn-outline-secondary" onClick={() => setReviewing(null)}>Close</button>
            {reviewMode === 'request' ? (
              <button className="btn btn-warning" disabled={busy || !reviewReason.trim()} onClick={() => approve('correction_requested')}>
                {busy ? 'Sending…' : 'Send request'}
              </button>
            ) : overrideReviewed ? (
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
        {reviewing?.correction_note && (
          <div className="alert alert-warning small">
            Modification requested: {reviewing.correction_note}
          </div>
        )}
        <Field label="Paid by" required htmlFor="expense-review-paid-by">
          <SelectInput id="expense-review-paid-by" value={reviewPaidBy} onChange={(e) => setReviewPaidBy(e.target.value)}>
            <option value="">Select who paid</option>
            <option value="agent">Service agent</option>
            <option value="company">Afritech Bridge</option>
          </SelectInput>
        </Field>
        {(reviewMode === 'request' || overrideReviewed) && (
          <>
            <div className="alert alert-warning small">
              {reviewMode === 'request'
                ? 'The submitter will be asked to correct and resubmit this expense.'
                : 'This expense is already approved or paid. A super admin can correct its status, but the reason is recorded in the audit trail.'}
            </div>
            <Field
              label={reviewMode === 'request' ? 'Reason for modification request' : 'Reason for changing this expense'}
              required
              htmlFor="expense-review-reason"
            >
              <TextArea id="expense-review-reason" value={reviewReason} onChange={(e) => setReviewReason(e.target.value)} rows={3} maxLength={500} autoFocus />
            </Field>
          </>
        )}
        {reviewing?.receipt_path && (
          <a href={`/uploads/${reviewing.receipt_path.split('/').pop()}`} target="_blank" rel="noreferrer" className="small"><i className="bi bi-paperclip me-1" />View receipt</a>
        )}
      </Modal>

      <Modal show={editOpen && !!editing} title={`Edit expense — ${fmtMoney(editing?.amount)}`} onClose={() => { setEditOpen(false); setEditing(null); }}
        footer={
          <>
            <button className="btn btn-outline-secondary" onClick={() => { setEditOpen(false); setEditing(null); }}>Cancel</button>
            <button className="btn btn-primary" onClick={saveEdit} disabled={busy}>
              {busy ? 'Saving…' : editing?.status === 'correction_requested' ? 'Resubmit' : 'Save changes'}
            </button>
          </>
        }
      >
        {error2 && <div className="alert alert-danger py-2 small">{error2}</div>}
        {editing?.correction_note && (
          <div className="alert alert-warning small">
            Modification requested: {editing.correction_note}
          </div>
        )}
        <form onSubmit={saveEdit}>
          <div className="row">
            <div className="col-md-6">
              <Field label="Amount (RWF)" required htmlFor="expense-edit-amount">
                <TextInput id="expense-edit-amount" type="number" step="0.01" min="0" value={editForm.amount} onChange={(e) => setEdit('amount', e.target.value)} required />
              </Field>
            </div>
            <div className="col-md-6">
              <Field label="Category" required htmlFor="expense-edit-category">
                <SelectInput id="expense-edit-category" value={editForm.category} onChange={(e) => setEdit('category', e.target.value)} required>
                  {categories.map((c) => <option key={c} value={c}>{c}</option>)}
                </SelectInput>
              </Field>
            </div>
          </div>
          <Field label="Description" required htmlFor="expense-edit-description">
            <TextInput id="expense-edit-description" value={editForm.description} onChange={(e) => setEdit('description', e.target.value)} required />
          </Field>
          <div className="row">
            <div className="col-md-4">
              <Field label="Expense date" htmlFor="expense-edit-date">
                <TextInput id="expense-edit-date" type="date" value={editForm.expense_date} onChange={(e) => setEdit('expense_date', e.target.value)} />
              </Field>
            </div>
            <div className="col-md-4">
              <Field label="Payment method" htmlFor="expense-edit-payment-method">
                <SelectInput id="expense-edit-payment-method" value={editForm.payment_method_id} onChange={(e) => setEdit('payment_method_id', e.target.value)}>
                  <option value="">Default</option>
                  {payments.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                </SelectInput>
              </Field>
            </div>
            <div className="col-md-4">
              <Field label="Paid by" required htmlFor="expense-edit-paid-by">
                <SelectInput id="expense-edit-paid-by" value={editForm.paid_by} onChange={(e) => setEdit('paid_by', e.target.value)} required>
                  <option value="">Select who paid</option>
                  <option value="agent">Service agent</option>
                  <option value="company">Afritech Bridge</option>
                </SelectInput>
              </Field>
            </div>
          </div>
          <Field label="Receipt (image or PDF)" htmlFor="expense-edit-receipt">
            <input id="expense-edit-receipt" type="file" className="form-control" accept="image/*,.pdf" onChange={(e) => setEdit('receipt', e.target.files?.[0] || null)} />
          </Field>
          <Field label="Notes"><TextArea value={editForm.notes} onChange={(e) => setEdit('notes', e.target.value)} rows={2} /></Field>
        </form>
      </Modal>
    </div>
  );
}