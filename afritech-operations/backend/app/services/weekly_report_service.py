"""Backend-authoritative weekly financial reconciliation workflow."""
import copy
import json
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from flask import current_app

from ..extensions import db
from ..models import (
    DailyClosing, Employee, Expense, MoMoSubmission, OfficialCostPayment,
    OutstandingAllocation, Payment, PaymentMethod, ServiceTransaction, User,
    WeeklyReport, WeeklyReportAdjustment, WeeklyReportExpense,
    WEEKLY_REPORT_TRANSITIONS, WEEKLY_REPORT_SUPER_ADMIN_OVERRIDES,
    ADJUSTMENT_KINDS, SHORTAGE_REASON_CATEGORIES,
    COST_PAYMENT_VERIFICATION_STATUSES, MOMO_PROVIDERS,
    WEEKLY_SUBMISSION_SOURCES, OFFICIAL_COST_PAYMENT_SOURCES,
    AGENT_SHORTAGE_REASON_CATEGORIES,
)
from ..auth.scope import service_agent_employee_ids
from .audit import audit
from .weekly_policy import (
    get_policy, period_label, submission_deadline, is_late, money,
    week_bounds, week_end_for, require_week_start, is_valid_week_start,
    normalize_week_start, week_window, in_week, business_timezone,
)
from .weekly_i18n import bilingual, t


class WeeklyReportError(Exception):
    """A validation failure that can name the exact field it belongs to.

    ``field`` is a stable frontend key (for example
    ``declared_submitted_amount``); ``details`` carries the row id when the
    error is attached to one transaction. Both travel in the JSON response so
    the UI can show and scroll to the real control instead of a generic alert.
    """
    def __init__(self, message, code='weekly_report.error', status=400,
                 field=None, details=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.field = field
        self.details = details or {}


def _dec(value):
    return Decimal(str(value or 0)).quantize(Decimal('0.01'))


def _str(value):
    return f'{_dec(value):.2f}'


def _json(value):
    return json.dumps(value, default=str, sort_keys=True)


def _loads(value, fallback=None):
    if not value:
        return fallback if fallback is not None else {}
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback if fallback is not None else {}


def _payment_status(transaction, payment_total):
    status = (transaction.status or '').lower()
    if status in ('cancelled', 'refunded', 'reversed'):
        return status
    if status in ('failed', 'unpaid', 'pending_payment'):
        return 'unpaid'
    customer_price = _dec(transaction.customer_price)
    if payment_total <= 0:
        return 'unpaid'
    if customer_price > 0 and payment_total < customer_price:
        return 'partially_paid'
    return 'paid'


def _joined(*parts):
    """Join data-only statement fragments without translating user text."""
    return ' | '.join(str(p) for p in parts if p not in (None, ''))


# Land Document applications are paid for by AfriTech Bridge. Their official
# cost is never agent-funded, so it must never be confirmed as a personal
# payment nor deducted from the expected remittance. Match the transaction's
# snapshotted Service label (the one shown in Transaction details) and the
# linked service code so older rows and renamed services are both covered.
COMPANY_FUNDED_SERVICE_NAMES = ('land document',)
COMPANY_FUNDED_SERVICE_CODES = ('ld',)


def is_company_funded_service(service_name=None, service=None):
    """True when a transaction's Service is an AfriTech Bridge-funded document."""
    values = [service_name]
    if service is not None:
        values.extend((getattr(service, 'name', None), getattr(service, 'code', None)))
    for value in values:
        if not value:
            continue
        normalized = ' '.join(str(value).strip().casefold().split())
        if normalized in COMPANY_FUNDED_SERVICE_CODES:
            return True
        if any(name in normalized for name in COMPANY_FUNDED_SERVICE_NAMES):
            return True
    return False


def is_auto_personal(claim_or_row):
    """True for the guided own-funds answer, from a model or a data row."""
    if claim_or_row is None:
        return False
    if isinstance(claim_or_row, dict):
        return bool(claim_or_row.get('auto_personal'))
    return bool(getattr(claim_or_row, 'auto_personal', False))


def has_personal_cost_credit(claim_or_row):
    """A verified manual claim or an auto answer awaiting report approval."""
    if claim_or_row is None:
        return False
    if isinstance(claim_or_row, dict):
        personal = bool(claim_or_row.get('personal_payment'))
        status = claim_or_row.get('verification_status')
    else:
        personal = bool(getattr(claim_or_row, 'personal_payment', False))
        status = getattr(claim_or_row, 'verification_status', None)
    if not personal:
        return False
    return status == 'verified' or (status == 'pending'
                                   and is_auto_personal(claim_or_row))


class WeeklyReportService:
    # ── generation / lookup ────────────────────────────────────────────────

    def ensure_report(self, employee, week_start, actor=None, notify_agent=True):
        """Idempotently create the single report for an agent/week."""
        if employee is None:
            raise WeeklyReportError('Employee not found', 'weekly_report.employee_not_found', 404)
        policy = get_policy()
        week_start = normalize_week_start(
            week_start or week_bounds(policy=policy)[0], policy)
        week_end = week_end_for(week_start, policy)

        existing = WeeklyReport.query.filter_by(
            employee_id=employee.id, week_start=week_start).first()
        if existing:
            return existing, False

        opening = self._opening_for(employee.id, week_start)
        report = WeeklyReport(
            report_number=self._report_number(employee, week_start),
            employee_id=employee.id,
            branch_id=employee.branch_id,
            week_start=week_start,
            week_end=week_end,
            due_at=submission_deadline(week_start, policy),
            timezone_name=policy['timezone'],
            period_label=period_label(week_start, week_end),
            status='late' if is_late(week_start) else 'draft',
            is_late=is_late(week_start),
            generated_by=actor.id if actor else None,
            opening_outstanding=opening,
        )
        db.session.add(report)
        try:
            db.session.flush()
        except Exception:
            # A concurrent worker may have won the unique-constraint race.
            db.session.rollback()
            existing = WeeklyReport.query.filter_by(
                employee_id=employee.id, week_start=week_start).first()
            if existing:
                return existing, False
            raise

        source = self._latest_approved_before(employee.id, week_start)
        if source is not None:
            allocation = OutstandingAllocation(
                employee_id=employee.id,
                report_id=report.id,
                source_report_id=source.id,
                reference_key=f'carry:{source.id}:{report.id}',
                kind='carry_forward',
                amount=opening,
                reason='Opening outstanding carried from the previous approved weekly report.',
                actor_id=actor.id if actor else None,
            )
            db.session.add(allocation)

        calc = self.build_calculation(report)
        self._apply_calculation(report, calc)
        calc['status'] = {'name': report.status}
        report.calculation = _json(self._with_statement(calc))
        db.session.flush()
        audit('weekly_report_generated', 'weekly_report', report.id,
              new_value={'report_number': report.report_number, 'status': report.status},
              user=actor)

        if notify_agent and employee.user_id:
            from .notifications import notify
            notify(employee.user_id, 'weekly_report_generated',
                   bilingual('notification.generated', period=report.period_label),
                   related_type='weekly_report', related_id=report.id,
                   rule='weekly-report-generation')
        return report, True

    def _report_number(self, employee, week_start):
        seq = WeeklyReport.query.filter_by(employee_id=employee.id).count() + 1
        return f'WR-{week_start:%Y%m%d}-{employee.id:04d}-{seq:03d}-{uuid.uuid4().hex[:5].upper()}'

    def _latest_approved_before(self, employee_id, week_start):
        return (WeeklyReport.query
                .filter_by(employee_id=employee_id, status='approved')
                .filter(WeeklyReport.week_start < week_start)
                .order_by(WeeklyReport.week_start.desc())
                .first())

    def _opening_for(self, employee_id, week_start):
        prior = self._latest_approved_before(employee_id, week_start)
        return _dec(prior.closing_outstanding if prior else 0)

    # Weekly reports are generated on Sunday, before the previous week can be
    # approved. A report that was generated while its predecessor was still in
    # review must be reconciled when that predecessor is finally approved.
    # `returned_for_correction` keeps a frozen snapshot, so its opening cannot
    # be recalculated without breaking that freeze; it is reconciled only when
    # the agent starts a fresh report for the week.
    _EDITABLE_FORWARD_STATUSES = ('draft', 'ready_for_submission', 'late')

    def _reconcile_forward(self, report, actor):
        """Carry an approved shortage into the next generated report.

        Only reports that are still editable are changed: submitted, under
        review, approved and rejected reports keep their frozen snapshot. The
        allocation row is kept in sync so the statement and audit history agree
        with the new opening balance.
        """
        balance = _dec(report.closing_outstanding or 0)
        target = (WeeklyReport.query
                  .filter_by(employee_id=report.employee_id)
                  .filter(WeeklyReport.week_start > report.week_start)
                  .filter(WeeklyReport.status.in_(self._EDITABLE_FORWARD_STATUSES))
                  .order_by(WeeklyReport.week_start.asc())
                  .first())
        if target is None:
            return None

        previous_opening = _dec(target.opening_outstanding or 0)
        allocation = next((a for a in target.allocations
                           if a.kind == 'carry_forward'), None)
        if previous_opening == balance and allocation is not None \
                and _dec(allocation.amount) == balance \
                and allocation.source_report_id == report.id:
            return target  # Already reconciled; keep the operation idempotent.

        target.opening_outstanding = balance
        self.refresh(target, actor)
        if allocation is None:
            allocation = OutstandingAllocation(
                employee_id=target.employee_id,
                report_id=target.id,
                source_report_id=report.id,
                reference_key=f'carry:{report.id}:{target.id}',
                kind='carry_forward',
                actor_id=actor.id if actor else None,
            )
            db.session.add(allocation)
        else:
            # Generation created this row from an older approved report. Move
            # it to the authoritative source and record the correction; the
            # report itself was still editable, so nothing is silently
            # rewritten on a locked report.
            audit('weekly_carry_forward_reconciled', 'weekly_outstanding_allocation',
                  allocation.id,
                  previous_value={'source_report_id': allocation.source_report_id,
                                  'amount': _str(_dec(allocation.amount))},
                  new_value={'source_report_id': report.id, 'amount': _str(balance)},
                  user=actor)
            allocation.source_report_id = report.id
            allocation.reference_key = f'carry:{report.id}:{target.id}'
            if actor is not None:
                allocation.actor_id = actor.id
        allocation.amount = balance
        allocation.reason = (
            'Opening outstanding carried from the previous approved weekly '
            f'report ({report.period_label}).')
        audit('weekly_report_carry_forward', 'weekly_report', target.id,
              previous_value={'opening_outstanding': _str(previous_opening)},
              new_value={'opening_outstanding': _str(balance),
                         'source_report_id': report.id},
              user=actor, reason=report.period_label)
        return target

    def _unwind_forward(self, report, actor, reason):
        """Undo a carry that approval pushed into an editable future report.

        Only a still-editable next report is touched, and only when its
        carry_forward allocation still points at this report. If an older
        approved week still owns a balance, the allocation is re-pointed at it
        instead of being discarded; otherwise it is removed. A later approved
        week owns its own opening balance, so its allocation is left alone.
        """
        target = (WeeklyReport.query
                  .filter_by(employee_id=report.employee_id)
                  .filter(WeeklyReport.week_start > report.week_start)
                  .filter(WeeklyReport.status.in_(self._EDITABLE_FORWARD_STATUSES))
                  .order_by(WeeklyReport.week_start.asc())
                  .first())
        if target is None:
            return None
        rows = [row for row in target.allocations
                if row.kind == 'carry_forward' and row.source_report_id == report.id]
        if not rows:
            return None

        previous_opening = _dec(target.opening_outstanding or 0)
        prior = self._latest_approved_before(target.employee_id, target.week_start)
        balance = _dec(prior.closing_outstanding if prior else 0)
        kept = rows[0]

        for row in rows[1:]:
            audit('weekly_carry_forward_reversed', 'weekly_outstanding_allocation', row.id,
                  previous_value={'source_report_id': row.source_report_id,
                                  'amount': _str(_dec(row.amount))},
                  new_value={'removed': True}, user=actor, reason=reason)
            db.session.delete(row)

        if prior is None:
            audit('weekly_carry_forward_reversed', 'weekly_outstanding_allocation', kept.id,
                  previous_value={'source_report_id': kept.source_report_id,
                                  'amount': _str(_dec(kept.amount))},
                  new_value={'removed': True}, user=actor, reason=reason)
            db.session.delete(kept)
        else:
            audit('weekly_carry_forward_reconciled', 'weekly_outstanding_allocation', kept.id,
                  previous_value={'source_report_id': kept.source_report_id,
                                  'amount': _str(_dec(kept.amount))},
                  new_value={'source_report_id': prior.id, 'amount': _str(balance)},
                  user=actor, reason=reason)
            kept.source_report_id = prior.id
            kept.reference_key = f'carry:{prior.id}:{target.id}'
            kept.amount = balance
            if actor is not None:
                kept.actor_id = actor.id
            kept.reason = (
                'Opening outstanding carried from the previous approved weekly '
                f'report ({prior.period_label}).')

        target.opening_outstanding = balance
        self.refresh(target, actor)
        audit('weekly_report_carry_forward_reversed', 'weekly_report', target.id,
              previous_value={'opening_outstanding': _str(previous_opening),
                              'source_report_id': report.id},
              new_value={'opening_outstanding': _str(balance),
                         'source_report_id': prior.id if prior else None},
              user=actor, reason=reason)
        return target

    def generate_for_all_agents(self, reference_date=None, actor=None, employee_ids=None):
        week_start, _ = week_bounds(reference_date or date.today(), get_policy())
        ids = service_agent_employee_ids()
        if employee_ids is not None:
            ids = ids & set(employee_ids)
        if not ids:
            return {'week_start': week_start.isoformat(), 'created': 0, 'existing': 0}
        employees = Employee.query.filter(Employee.id.in_(ids)).all()
        created = existing = 0
        for employee in employees:
            report, was_created = self.ensure_report(employee, week_start, actor=actor)
            if was_created:
                created += 1
            else:
                existing += 1
        # The caller owns the transaction: the REST route commits after a
        # successful response, and `automation.run_all()` commits after each
        # SAVEPOINT. Committing here would invalidate that SAVEPOINT.
        return {'week_start': week_start.isoformat(), 'created': created,
                'existing': existing, 'total': len(employees)}

    # ── calculation ────────────────────────────────────────────────────────

    def _outstanding_adjustment_total(self, report):
        """Net approved waiver/correction allocations, excluding carry-forward."""
        return sum(
            (_dec(a.amount) for a in report.allocations
             if a.kind in ('outstanding_correction', 'outstanding_waiver')),
            Decimal('0'),
        )

    @staticmethod
    def _cost_claim_view(claim, transaction=None):
        """Data-only claim view. Phone numbers are masked at the boundary."""
        if claim is None:
            view = {
                'id': None, 'payment_source': 'unknown', 'personal_payment': None,
                'auto_personal': False,
                'amount': '0.00', 'is_partial': False, 'provider': None, 'reference': None,
                'paid_at': None, 'sender_phone': None, 'evidence_name': None,
                'notes': None, 'verification_status': 'not_claimed',
                'verification_note': None,
            }
        else:
            data = claim.to_dict(include_sensitive=True)
            view = {
                'id': data['id'],
                'payment_source': data.get('payment_source') or 'not_paid',
                'personal_payment': data['personal_payment'],
                'auto_personal': bool(data.get('auto_personal')),
                'amount': _str(data['amount']),
                'is_partial': data['is_partial'],
                'provider': data['provider'],
                'reference': data['reference'],
                'paid_at': data['paid_at'],
                'sender_phone': data['sender_phone'],
                'evidence_name': data['evidence_name'],
                'notes': data['notes'],
                'verification_status': data['verification_status'],
                'verification_note': data['verification_note'],
            }
        if is_company_funded_service(
                getattr(transaction, 'service_name', None),
                getattr(transaction, 'service', None)):
            # Land Document costs are confirmed as company-paid automatically;
            # a legacy personal claim on one of them is never a deduction.
            view.update({
                'payment_source': 'company', 'personal_payment': False,
                'auto_personal': False,
                'amount': '0.00', 'is_partial': False, 'auto_company_funded': True,
            })
        else:
            view['auto_company_funded'] = False
        return view

    @classmethod
    def _verified_cost_credit(cls, claim, transaction=None):
        """Credit a verified claim or an auto own-funds answer awaiting approval."""
        if not has_personal_cost_credit(claim):
            return Decimal('0')
        txn = transaction or getattr(claim, 'transaction', None)
        if is_company_funded_service(
                getattr(txn, 'service_name', None), getattr(txn, 'service', None)):
            # AfriTech Bridge pays Land Document costs; never credit the agent.
            return Decimal('0')
        return max(Decimal('0'), _dec(claim.amount))

    def _reviewed_expense_rows(self, report):
        """Return reviewed expenses that reduce this report's remittance.

        Shared by live drafts and the returned-for-correction preview so the
        visible expense list and expected amount cannot disagree before the
        agent resubmits.
        """
        policy = get_policy()
        expense_rows = []
        expense_total = Decimal('0')
        user = User.query.get(report.employee.user_id) if report.employee and report.employee.user_id else None
        if not user:
            return expense_rows, expense_total

        candidates = (Expense.query
                      .filter(Expense.submitted_by == user.id,
                              Expense.expense_date >= report.week_start,
                              Expense.expense_date <= report.week_end,
                              Expense.status.in_(['approved', 'paid']))
                      .all())
        funded_codes = set(policy['collection_funded_payment_methods'])
        for exp in candidates:
            method_code = exp.payment_method.code if exp.payment_method else None
            if exp.paid_by in ('agent', 'company'):
                # Both approved and paid rows have been reviewed; the payer,
                # not the status or payment method, decides the deduction.
                deductible = exp.paid_by == 'agent'
            else:
                # Historical rows: preserve the previous payment-method rule
                # until an administrator records the real payer.
                deductible = (not funded_codes or method_code in funded_codes)
            if not deductible:
                continue
            linked = WeeklyReportExpense.query.filter_by(expense_id=exp.id).first()
            if linked and linked.report_id != report.id:
                continue  # never deduct the same expense twice
            expense_total += _dec(exp.amount)
            expense_rows.append({
                'id': exp.id,
                'date': exp.expense_date.isoformat(),
                'category': exp.category,
                'description': exp.description,
                'amount': _str(exp.amount),
                'paid_by': exp.paid_by,
                'payment_source': method_code,
                'payment_status': exp.status,
                'receipt_path': exp.receipt_path,
                'notes': exp.notes,
                'approved_by': exp.approved_by,
                'approver_name': (exp.approver.email if exp.approver else None),
            })
        return expense_rows, expense_total

    def build_calculation(self, report):
        """Recompute from source records only. Never called on locked reports."""
        policy = get_policy()
        eligible_statuses = set(policy['eligible_transaction_statuses'])
        ineligible_statuses = set(policy['ineligible_transaction_statuses'])

        txns = (ServiceTransaction.query
                .filter_by(employee_id=report.employee_id)
                .filter(ServiceTransaction.transaction_date >= report.week_start,
                        ServiceTransaction.transaction_date <= report.week_end)
                .order_by(ServiceTransaction.transaction_date,
                          ServiceTransaction.transaction_number)
                .all())

        claims = OfficialCostPayment.query.filter_by(report_id=report.id).all()
        claims_by_txn = {}
        claim_rows = []
        for claim in claims:
            claims_by_txn.setdefault(claim.transaction_id, []).append(claim)
            row = claim.to_dict()
            row['auto_company_funded'] = is_company_funded_service(
                getattr(claim.transaction, 'service_name', None),
                getattr(claim.transaction, 'service', None))
            if row['auto_company_funded']:
                # A legacy personal claim on a Land Document cost must not
                # reach the snapshot, calculation view or exports as deductible.
                row.update({
                    'payment_source': 'company', 'personal_payment': False,
                    'auto_personal': False,
                    'amount': '0.00', 'is_partial': False,
                })
            claim_rows.append(row)

        txn_rows = []
        eligible = []
        collections = Decimal('0')
        service_costs = Decimal('0')
        commission = Decimal('0')
        verified_cost_amount = Decimal('0')

        for txn in txns:
            payment_total = sum((_dec(p.amount) for p in txn.payments), Decimal('0'))
            # This is the CUSTOMER's payment status. It never proves that the
            # official cost was paid by the agent from her own phone.
            payment_status = _payment_status(txn, payment_total)
            is_eligible = (txn.status in eligible_statuses
                           and txn.status not in ineligible_statuses
                           and payment_status in ('paid', 'partially_paid'))
            company_funded = is_company_funded_service(
                txn.service_name, getattr(txn, 'service', None))
            cost_claim = (claims_by_txn.get(txn.id) or [None])[0]
            claim_view = self._cost_claim_view(cost_claim, txn)
            row = {
                'id': txn.id,
                'transaction_number': txn.transaction_number,
                'date': txn.transaction_date.isoformat(),
                'status': txn.status,
                'payment_status': payment_status,
                'service_name': txn.service_name,
                'company_funded': company_funded,
                'auto_company_funded': company_funded,
                'client_name': txn.client.full_name if txn.client else None,
                'customer_price': _str(txn.customer_price),
                'official_cost': _str(txn.official_cost),
                'payment_amount': _str(payment_total),
                'gross_profit': _str(txn.gross_profit),
                'commission_amount': _str(txn.commission_amount),
                'payment_method': (txn.payment_method.name if txn.payment_method else None),
                'is_eligible': is_eligible,
                'cost_payment_claim_id': claim_view['id'],
                'official_cost_payment_status': claim_view['verification_status'],
                'official_cost_payment_source': claim_view['payment_source'],
                'personal_payment': claim_view['personal_payment'],
                'auto_personal': claim_view['auto_personal'],
                'personal_payment_amount': claim_view['amount'],
                'personal_payment_reference': claim_view['reference'],
                'personal_payment_evidence_name': claim_view['evidence_name'],
                'personal_payment_note': claim_view['verification_note'],
            }
            txn_rows.append(row)
            if is_eligible:
                eligible.append(txn)
                collections += payment_total
                service_costs += _dec(txn.official_cost)
                commission += _dec(txn.commission_amount)
            # A personal cost is money the agent paid out. The customer's
            # payment status decides whether the sale contributes collections,
            # but it must not hide a cost the agent already funded. Use the same
            # claim-based rule here as the post-submit overlay so the deduction
            # appears immediately and never changes at submission.
            if policy['deduct_verified_service_costs'] and not company_funded:
                for claim in claims_by_txn.get(txn.id, []):
                    verified_cost_amount += self._verified_cost_credit(claim, txn)

        # Daily closings: use the existing triage helper rather than a second
        # implementation of daily arithmetic. Missing closings stay `None`.
        from ..routes.closings import triage_daily_totals
        closing_rows = []
        missing = []
        day = report.week_start
        while day <= report.week_end:
            closing = DailyClosing.query.filter_by(
                employee_id=report.employee_id, closing_date=day).first()
            daily = triage_daily_totals(report.employee_id, day)
            base = {
                'date': day.isoformat(),
                'closing_id': closing.id if closing else None,
                'status': closing.status if closing else 'missing',
                'transaction_count': daily['transaction_count'],
                'collections': _str(daily['customer_payments']),
                'service_costs': _str(daily['service_costs']),
                'expected_cash': _str(daily['expected_cash']) if closing else None,
                'actual_cash': _str(closing.actual_cash) if closing else None,
                'difference': _str(closing.cash_difference) if closing else None,
                'submitted_at': closing.submitted_at.isoformat() if closing and closing.submitted_at else None,
                'comments': closing.notes if closing else None,
            }
            closing_rows.append(base)
            if not closing:
                missing.append(day.isoformat())
            day += timedelta(days=1)

        # Expenses: only reviewed (approved/paid) expenses the service agent
        # paid reduce the amount she must submit. Afritech Bridge-paid expenses
        # are already settled by the company and must not reduce the agent's
        # remittance. Legacy rows without a payer keep the old collection-funded
        # rule.
        expense_rows, expense_total = self._reviewed_expense_rows(report)

        momo_rows = [
            {
                'id': m.id,
                'provider': m.provider,
                'reference': m.reference,
                'amount': _str(m.amount),
                'submitted_at': m.submitted_at.isoformat() if m.submitted_at else None,
                'sender_phone': MoMoSubmission.mask_phone(m.sender_phone),
                'recipient_phone': MoMoSubmission.mask_phone(m.recipient_phone),
                'confirmation_code': m.confirmation_code,
                'notes': m.notes,
                'evidence_path': m.evidence_path,
                'evidence_name': m.evidence_name,
                'verification_status': m.verification_status,
                'verified_by': m.verified_by,
                'verification_note': m.verification_note,
            }
            for m in report.momo_submissions
        ]
        momo_reported = sum((_dec(m['amount']) for m in momo_rows), Decimal('0'))
        momo_verified = sum((_dec(m['amount']) for m in momo_rows
                             if m['verification_status'] == 'verified'), Decimal('0'))

        adjustments = [a.to_dict() for a in report.adjustments]
        allocation_rows = [a.to_dict() for a in report.allocations]
        adjustment_totals = self._adjustment_totals(adjustments)
        provider_payments = verified_cost_amount + adjustment_totals['provider_payment']
        total_collection_expenses = expense_total + adjustment_totals['collection_expense']
        commission_retained = (commission if policy['commission_retained']
                               else adjustment_totals['commission_retained'])

        # Base is deliberately stored so reviewer adjustments can be applied to
        # a locked snapshot without re-reading mutable source tables or being
        # added twice. Personal cost credits are stored separately so a reviewer
        # can verify/reject them after submission without freezing an incorrect
        # expected remittance.
        pre_cost_expected = (_dec(report.opening_outstanding) + collections
                             - expense_total)
        base_expected = pre_cost_expected - verified_cost_amount
        expected = (base_expected
                    + adjustment_totals['authorized_receipt']
                    - adjustment_totals['provider_payment']
                    - adjustment_totals['collection_expense']
                    - adjustment_totals['authorized_refund']
                    - adjustment_totals['other_outflow']
                    - commission_retained)
        shortage = max(Decimal('0'), expected - momo_verified)
        surplus = max(Decimal('0'), momo_verified - expected)
        # The declaration never clears the reviewed verified shortage, but it
        # is the amount the agent acknowledges she still owes. On approval that
        # acknowledged remaining balance is what moves into the next week.
        declared = _dec(report.declared_submitted_amount)
        declared_shortage = max(Decimal('0'), expected - declared)
        declared_surplus = max(Decimal('0'), declared - expected)
        outstanding_delta = self._outstanding_adjustment_total(report)
        declared_submission = bool(getattr(report, '_declaration_provided', False))
        carry_deduction = self._carry_deduction(
            {'declared_submission': declared_submission},
            declared, momo_verified)
        closing_outstanding = max(
            Decimal('0'), expected - carry_deduction + outstanding_delta)

        source = {
            'policy': policy,
            'period': {
                'week_start': report.week_start.isoformat(),
                'week_end': report.week_end.isoformat(),
                'due_at': report.due_at.isoformat() if report.due_at else None,
                'label': report.period_label,
            },
            'agent': {
                'employee_id': report.employee_id,
                'name': report.employee.full_name if report.employee else None,
                'branch_id': report.branch_id,
            },
            'components': {
                'opening_outstanding': _str(report.opening_outstanding),
                'eligible_collections': _str(collections),
                'service_costs': _str(service_costs),
                'verified_service_costs': _str(verified_cost_amount),
                'eligible_expense_total': _str(expense_total),
                'pre_personal_cost_expected': _str(pre_cost_expected),
                'base_expected_remittance': _str(base_expected),
                'authorized_receipts': _str(adjustment_totals['authorized_receipt']),
                'verified_provider_payments': _str(provider_payments),
                'approved_collection_expenses': _str(total_collection_expenses),
                'authorized_refunds': _str(adjustment_totals['authorized_refund']),
                'other_outflows': _str(adjustment_totals['other_outflow']),
                'commission_retained': _str(commission_retained),
                'expected_remittance': _str(expected),
                'agent_reported_submitted': _str(momo_reported),
                'verified_submitted': _str(momo_verified),
                'declared_submitted_amount': _str(declared),
                'submission_funding_source': report.submission_funding_source,
                'declared_shortage_amount': _str(declared_shortage),
                'declared_surplus_amount': _str(declared_surplus),
                'shortage_amount': _str(shortage),
                'surplus_amount': _str(surplus),
                'commission_earned': _str(commission),
                'closing_outstanding': _str(closing_outstanding),
            },
            'eligible_transaction_count': len(eligible),
            'transaction_count': len(txns),
            'transactions': txn_rows,
            'daily_closings': closing_rows,
            'missing_closings': missing,
            'closing_override': {
                'reason': report.missing_closing_override_reason,
                'authorized_by': report.missing_closing_override_by,
                'authorized_at': report.missing_closing_override_at.isoformat()
                if report.missing_closing_override_at else None,
            },
            'expenses': expense_rows,
            'momo_submissions': momo_rows,
            'official_cost_payments': claim_rows,
            'adjustments': adjustments,
            'allocations': allocation_rows,
            'declaration': {
                'declared_submitted_amount': _str(report.declared_submitted_amount),
                'declared_submission': bool(declared_submission),
                'submission_funding_source': report.submission_funding_source,
                'shortage_reason_category': report.shortage_reason_category,
                'shortage_explanation': report.shortage_explanation,
                'shortage_evidence_name': report.shortage_evidence_name,
                'expected_resolution_date': report.expected_resolution_date.isoformat()
                if report.expected_resolution_date else None,
                'override_reason': report.override_reason,
            },
            'workflow': {
                'status': report.status,
                'reviewer_id': report.reviewer_id,
                'approved_by': report.approved_by,
                'approved_at': report.approved_at.isoformat() if report.approved_at else None,
                'adjustment_count': len(adjustments),
            },
        }
        return self._with_statement(source)

    def _adjustment_totals(self, adjustments):
        totals = {
            'authorized_receipt': Decimal('0'),
            'provider_payment': Decimal('0'),
            'collection_expense': Decimal('0'),
            'authorized_refund': Decimal('0'),
            'other_outflow': Decimal('0'),
            'commission_retained': Decimal('0'),
        }
        for row in adjustments:
            kind = row.get('kind')
            if kind in totals:
                # original → adjusted is an audited delta, never a second
                # absolute amount added on top of the source total.
                totals[kind] += _dec(row.get('adjusted_amount')) - _dec(row.get('original_amount'))
        return totals

    @staticmethod
    def _carry_deduction(declaration, declared, verified):
        """Amount cleared from the balance that moves into next week.

        A guided submission declares what was sent, so the declared remaining
        balance is what the agent acknowledges owing. A later verification can
        only reduce that acknowledgement further; unverified reports never do.
        Older reports without a declaration marker keep the verified-only rule.
        """
        if declaration and declaration.get('declared_submission'):
            return max(declared, verified)
        return verified

    @staticmethod
    def _with_forward_views(payload):
        """Expose the forward-looking breakdown without changing the formula.

        `expected_remittance` already includes opening outstanding. These
        read-only views make the split explicit for the agent and reviewer:
        what this week produced, what was brought forward, the total to submit,
        and what remains after a declaration or after verification. The closing
        balance is the authoritative amount that can be carried into the next
        week once the report is approved.
        """
        c = payload['components']
        expected = _dec(c.get('expected_remittance'))
        opening = _dec(c.get('opening_outstanding'))
        declared = _dec(c.get('declared_submitted_amount'))
        verified = _dec(c.get('verified_submitted'))
        closing = _dec(c.get('closing_outstanding'))
        c['week_expected_amount'] = _str(expected - opening)
        c['total_expected_amount'] = _str(expected)
        c['money_to_submit'] = _str(expected)
        c['remaining_after_declaration'] = _str(max(Decimal('0'), expected - declared))
        c['remaining_after_verification'] = _str(max(Decimal('0'), expected - verified))
        c['carry_forward_amount'] = _str(closing)
        return payload

    def _with_statement(self, payload):
        c = payload['components']
        self._with_forward_views(payload)
        declaration = payload.get('declaration') or {}
        closing_rows = payload.get('daily_closings') or []
        present = sum(1 for row in closing_rows if row.get('closing_id'))
        override = payload.get('closing_override') or {}
        workflow = payload.get('workflow') or {}
        status = (payload['status']['name'] if isinstance(payload.get('status'), dict)
                  else payload.get('status') or workflow.get('status') or '')

        claim_count = len(payload.get('official_cost_payments') or [])
        verified_claims = sum(
            1 for row in (payload.get('official_cost_payments') or [])
            if has_personal_cost_credit(row)
        )
        values = [
            _joined(payload['period'].get('label'), payload['agent'].get('name')),
            c['opening_outstanding'],
            str(payload['eligible_transaction_count']),
            c['eligible_collections'],
            _joined(c['service_costs'],
                    f'agent-paid verified={_str(c["verified_service_costs"])}',
                    f'claims={verified_claims}/{claim_count}'),
            c['authorized_receipts'],
            c['verified_provider_payments'],
            c['approved_collection_expenses'],
            c['authorized_refunds'],
            c['other_outflows'],
            c['commission_retained'],
            c['expected_remittance'],
            _joined(
                c['agent_reported_submitted'],
                f'declared={c["declared_submitted_amount"]}',
                f'funded_by={c["submission_funding_source"]}',
            ),
            c['verified_submitted'],
            c['shortage_amount'],
            c['surplus_amount'],
            _joined(
                declaration.get('shortage_reason_category'),
                declaration.get('shortage_explanation'),
                declaration.get('shortage_evidence_name'),
                declaration.get('expected_resolution_date'),
                declaration.get('override_reason'),
            ) or '—',
            c['commission_earned'],
            _joined(
                f'{present}/{len(closing_rows) or 7}',
                'missing: ' + ', '.join(payload.get('missing_closings') or [])
                if payload.get('missing_closings') else None,
                override.get('reason'),
            ),
            _joined(
                c['closing_outstanding'],
                f'allocations={len(payload.get("allocations") or [])}',
            ),
            _joined(
                status,
                f'adjustments={workflow.get("adjustment_count", len(payload.get("adjustments") or []))}',
                f'reviewer={workflow.get("reviewer_id")}' if workflow.get('reviewer_id') else None,
                f'approved_by={workflow.get("approved_by")}' if workflow.get('approved_by') else None,
            ),
        ]
        payload['statement'] = [
            {'item': i + 1, 'key': f'statement.{i + 1}', 'value': value}
            for i, value in enumerate(values[:21])
        ]
        return payload

    def refresh(self, report, actor=None, force=False):
        """Refresh a draft calculation; locked reports use the frozen snapshot."""
        if report.status in ('submitted', 'under_financial_review',
                             'returned_for_correction', 'approved', 'rejected'):
            if report.snapshot:
                payload = self.apply_overlays(_loads(report.snapshot), report)
                self._apply_calculation(report, payload)
                report.calculation = _json(payload)
            return _loads(report.calculation or report.snapshot, {})
        payload = self.build_calculation(report)
        self._apply_calculation(report, payload)
        payload['status'] = {'name': report.status}
        report.calculation = _json(self._with_statement(payload))
        return _loads(report.calculation)

    def apply_overlays(self, snapshot, report):
        """Reapply reviewer verification/adjustments to the frozen snapshot."""
        payload = copy.deepcopy(snapshot)
        momo_by_id = {m.id: m for m in report.momo_submissions}
        claim_by_id = {c.id: c for c in report.cost_payment_claims}
        verified_cost_amount = Decimal('0')

        # Cost amounts and source payment facts stay frozen in the snapshot;
        # only the reviewer's verification decision and note are live overlays,
        # exactly as for MoMo transfers.
        claim_rows = []
        claim_ids = set()

        def company_funded_claim(claim, row):
            txn = claim.transaction
            if not is_company_funded_service(
                    getattr(txn, 'service_name', None), getattr(txn, 'service', None)):
                return False
            # Snapshots stay frozen, but the displayed payer and any deduction
            # are corrected for Land Document costs on every overlay pass.
            row.update({
                'payment_source': 'company', 'personal_payment': False,
                'auto_personal': False,
                'amount': '0.00', 'is_partial': False, 'auto_company_funded': True,
                'service_name': getattr(txn, 'service_name', None),
            })
            return True

        for row in payload.get('official_cost_payments', []):
            claim = claim_by_id.get(row.get('id'))
            if claim is None:
                continue
            row['auto_personal'] = is_auto_personal(claim)
            row['verification_status'] = claim.verification_status
            row['verified_by'] = claim.verified_by
            row['verified_at'] = claim.verified_at.isoformat() if claim.verified_at else None
            row['verification_note'] = claim.verification_note
            claim_rows.append(row)
            claim_ids.add(claim.id)
            verified_cost_amount += self._verified_cost_credit(claim)
            company_funded_claim(claim, row)
        for extra in report.cost_payment_claims:
            if extra.id in claim_ids:
                continue
            row = extra.to_dict()
            claim_rows.append(row)
            claim_ids.add(extra.id)
            verified_cost_amount += self._verified_cost_credit(extra)
            company_funded_claim(extra, row)
        payload['official_cost_payments'] = claim_rows
        claim_by_txn = {}
        for row in claim_rows:
            claim_by_txn.setdefault(row.get('transaction_id'), row)
        for txn_row in payload.get('transactions', []):
            claim_row = claim_by_txn.get(txn_row.get('id'))
            company_funded = bool(txn_row.get('company_funded')) or is_company_funded_service(
                txn_row.get('service_name'))
            txn = next((c.transaction for c in report.cost_payment_claims
                        if claim_row and c.id == claim_row.get('id')), None)
            view = self._cost_claim_view(
                next((c for c in report.cost_payment_claims
                      if claim_row and c.id == claim_row.get('id')), None), txn)
            txn_row['company_funded'] = company_funded
            txn_row['auto_company_funded'] = company_funded
            if company_funded:
                view.update({
                    'payment_source': 'company', 'personal_payment': False,
                    'amount': '0.00', 'is_partial': False,
                })
            txn_row['cost_payment_claim_id'] = view['id']
            txn_row['official_cost_payment_status'] = view['verification_status']
            txn_row['official_cost_payment_source'] = view['payment_source']
            txn_row['personal_payment'] = view['personal_payment']
            txn_row['auto_personal'] = view['auto_personal']
            txn_row['personal_payment_amount'] = view['amount']
            txn_row['personal_payment_reference'] = view['reference']
            txn_row['personal_payment_evidence_name'] = view['evidence_name']
            txn_row['personal_payment_note'] = view['verification_note']

        momo_reported = Decimal('0')
        momo_verified = Decimal('0')
        live_rows = []
        live_ids = set()
        for row in payload.get('momo_submissions', []):
            source = momo_by_id.get(row.get('id'))
            if source is None:
                # A transfer deleted while the report was returned for
                # correction must not remain in the locked statement.
                continue
            row['verification_status'] = source.verification_status
            row['verified_by'] = source.verified_by
            row['verification_note'] = source.verification_note
            live_rows.append(row)
            live_ids.add(source.id)
            momo_reported += _dec(row['amount'])
            if source.verification_status == 'verified':
                momo_verified += _dec(row['amount'])
        for extra in report.momo_submissions:
            if extra.id not in live_ids:
                row = {
                    'id': extra.id, 'provider': extra.provider, 'reference': extra.reference,
                    'amount': _str(extra.amount),
                    'submitted_at': extra.submitted_at.isoformat() if extra.submitted_at else None,
                    'sender_phone': MoMoSubmission.mask_phone(extra.sender_phone),
                    'recipient_phone': MoMoSubmission.mask_phone(extra.recipient_phone),
                    'confirmation_code': extra.confirmation_code,
                    'notes': extra.notes, 'evidence_path': extra.evidence_path,
                    'evidence_name': extra.evidence_name,
                    'verification_status': extra.verification_status,
                    'verified_by': extra.verified_by,
                    'verification_note': extra.verification_note,
                }
                live_rows.append(row)
                live_ids.add(extra.id)
                momo_reported += _dec(row['amount'])
                if extra.verification_status == 'verified':
                    momo_verified += _dec(row['amount'])
        payload['momo_submissions'] = live_rows

        payload['adjustments'] = [a.to_dict() for a in report.adjustments]
        payload['allocations'] = [a.to_dict() for a in report.allocations]
        # The submission marker belongs to the frozen declaration. Keep it when
        # refreshing live verification/adjustment overlays; otherwise an
        # acknowledged remaining balance would silently revert to the old
        # verified-only carry rule.
        snapshot_declaration = payload.get('declaration') or {}
        declared_submission = snapshot_declaration.get('declared_submission', False)
        payload['declaration'] = {
            'declared_submitted_amount': _str(report.declared_submitted_amount),
            'declared_submission': bool(declared_submission),
            'submission_funding_source': report.submission_funding_source,
            'shortage_reason_category': report.shortage_reason_category,
            'shortage_explanation': report.shortage_explanation,
            'shortage_evidence_name': report.shortage_evidence_name,
            'expected_resolution_date': report.expected_resolution_date.isoformat()
            if report.expected_resolution_date else None,
            'override_reason': report.override_reason,
        }
        payload['closing_override'] = {
            'reason': report.missing_closing_override_reason,
            'authorized_by': report.missing_closing_override_by,
            'authorized_at': report.missing_closing_override_at.isoformat()
            if report.missing_closing_override_at else None,
        }
        payload['workflow'] = {
            'status': report.status,
            'reviewer_id': report.reviewer_id,
            'approved_by': report.approved_by,
            'approved_at': report.approved_at.isoformat() if report.approved_at else None,
            'adjustment_count': len(payload['adjustments']),
        }
        totals = self._adjustment_totals(payload['adjustments'])
        c = payload.setdefault('components', {})
        policy = payload.get('policy') or get_policy()
        # Snapshot stores source totals before reviewer adjustments. Personal
        # official-cost credits are a live overlay so verification decisions
        # recorded after submission are reflected without rewriting source rows.
        base_expenses = _dec(c.get('eligible_expense_total',
                                   c.get('approved_collection_expenses')))
        pre_cost_expected = c.get('pre_personal_cost_expected')
        if pre_cost_expected is None:
            base_expected = (_dec(c.get('expected_remittance'))
                             - _dec(c.get('authorized_receipts'))
                             + _dec(c.get('verified_provider_payments'))
                             - _dec(c.get('eligible_expense_total',
                                          c.get('approved_collection_expenses')))
                             + _dec(c.get('authorized_refunds'))
                             + _dec(c.get('other_outflows'))
                             + _dec(c.get('commission_retained')))
            # Older snapshots embedded the old payment-status-derived cost in
            # `base_expected_remittance`; remove it to recover the source base.
            if c.get('base_expected_remittance'):
                base_expected = _dec(c['base_expected_remittance'])
            pre_cost_expected = base_expected + _dec(c.get('verified_service_costs'))
        pre_cost_expected = _dec(pre_cost_expected)
        if report.status == 'returned_for_correction':
            # Returning a report opens a correction cycle. Re-read reviewed
            # expenses so a newly approved agent-paid expense is visible and
            # reduces expected remittance before the agent resubmits. Submitted,
            # approved and rejected reports keep their frozen snapshot.
            expense_rows, live_expenses = self._reviewed_expense_rows(report)
            payload['expenses'] = expense_rows
            pre_cost_expected += base_expenses - live_expenses
            base_expenses = live_expenses
        verified_costs = (verified_cost_amount
                          if policy.get('deduct_verified_service_costs', True)
                          else Decimal('0'))
        base_expected = pre_cost_expected - verified_costs
        provider_payments = verified_costs + totals['provider_payment']
        collection_expenses = base_expenses + totals['collection_expense']
        commission_retained = (_dec(c.get('commission_earned'))
                               if policy.get('commission_retained')
                               else totals['commission_retained'])
        expected = (base_expected
                    + totals['authorized_receipt']
                    - totals['provider_payment']
                    - totals['collection_expense']
                    - totals['authorized_refund']
                    - totals['other_outflow']
                    - commission_retained)
        declared = _dec(report.declared_submitted_amount)
        carry_deduction = self._carry_deduction(
            payload.get('declaration'), declared, momo_verified)
        closing_outstanding = max(
            Decimal('0'),
            expected - carry_deduction + self._outstanding_adjustment_total(report),
        )
        c['pre_personal_cost_expected'] = _str(pre_cost_expected)
        c['base_expected_remittance'] = _str(base_expected)
        c['eligible_expense_total'] = _str(base_expenses)
        c['verified_service_costs'] = _str(verified_costs)
        c['authorized_receipts'] = _str(totals['authorized_receipt'])
        c['verified_provider_payments'] = _str(provider_payments)
        c['approved_collection_expenses'] = _str(collection_expenses)
        c['authorized_refunds'] = _str(totals['authorized_refund'])
        c['other_outflows'] = _str(totals['other_outflow'])
        c['commission_retained'] = _str(commission_retained)
        c['expected_remittance'] = _str(expected)
        c['agent_reported_submitted'] = _str(momo_reported)
        c['verified_submitted'] = _str(momo_verified)
        c['declared_submitted_amount'] = _str(declared)
        c['submission_funding_source'] = report.submission_funding_source
        c['declared_shortage_amount'] = _str(max(Decimal('0'), expected - declared))
        c['declared_surplus_amount'] = _str(max(Decimal('0'), declared - expected))
        c['shortage_amount'] = _str(max(Decimal('0'), expected - momo_verified))
        c['surplus_amount'] = _str(max(Decimal('0'), momo_verified - expected))
        c['opening_outstanding'] = _str(report.opening_outstanding)
        c['closing_outstanding'] = _str(closing_outstanding)
        payload['status'] = {'name': report.status}
        return self._with_statement(payload)

    def _apply_calculation(self, report, payload):
        c = payload.get('components', {})
        report.opening_outstanding = _dec(c.get('opening_outstanding'))
        report.eligible_collections = _dec(c.get('eligible_collections'))
        report.service_costs = _dec(c.get('service_costs'))
        report.authorized_receipts = _dec(c.get('authorized_receipts'))
        report.verified_provider_payments = _dec(c.get('verified_provider_payments'))
        report.approved_collection_expenses = _dec(c.get('approved_collection_expenses'))
        report.authorized_refunds = _dec(c.get('authorized_refunds'))
        report.other_outflows = _dec(c.get('other_outflows'))
        report.commission_retained = _dec(c.get('commission_retained'))
        report.expected_remittance = _dec(c.get('expected_remittance'))
        report.agent_reported_submitted = _dec(c.get('agent_reported_submitted'))
        report.verified_submitted = _dec(c.get('verified_submitted'))
        report.shortage_amount = _dec(c.get('shortage_amount'))
        report.surplus_amount = _dec(c.get('surplus_amount'))
        report.commission_earned = _dec(c.get('commission_earned'))
        if c.get('closing_outstanding') is not None:
            report.closing_outstanding = _dec(c['closing_outstanding'])

    # ── workflow ───────────────────────────────────────────────────────────

    def transition(self, report, target, actor=None, reason=None, audit_action=None):
        if target not in WEEKLY_REPORT_TRANSITIONS.get(report.status, []):
            raise WeeklyReportError(
                f'Cannot move report from {report.status} to {target}',
                'weekly_report.invalid_transition', 409)
        previous = report.status
        report.status = target
        if target == 'late':
            report.is_late = True
        if target == 'submitted':
            report.submitted_by = actor.id if actor else report.submitted_by
            report.submitted_at = datetime.now(timezone.utc)
            report.reviewer_id = None
            report.reviewed_at = None
            report.correction_note = None
            report.rejection_reason = None
        if target == 'under_financial_review':
            report.reviewer_id = actor.id if actor else None
            report.reviewed_at = datetime.now(timezone.utc)
        if target == 'returned_for_correction':
            report.correction_note = reason
        if target == 'rejected':
            report.rejection_reason = reason
            report.rejected_at = datetime.now(timezone.utc)
        audit(audit_action or f'weekly_report_{target}', 'weekly_report', report.id,
              previous_value={'status': previous},
              new_value={'status': target, 'version': report.current_version},
              user=actor, reason=reason)
        return report

    @staticmethod
    def _is_super_admin(actor):
        if actor is None:
            return False
        if getattr(actor, 'is_super_admin', False):
            return True
        return 'super_admin' in (getattr(actor, 'role_codes', None) or [])

    def super_admin_set_status(self, report, target, actor, reason=None):
        """Correct an approved report without widening the normal workflow.

        This is intentionally separate from ``transition()``: approved reports
        stay terminal for every reviewer, manager and accountant. A super admin
        supplies a reason, the action is audited, approval metadata is cleared,
        and any carry already pushed into an editable next week is unwound.
        Financial source facts and the frozen submission snapshot are untouched.
        """
        if not self._is_super_admin(actor):
            raise WeeklyReportError(
                'Only a super admin can change an approved report',
                'weekly_report.super_admin_required', 403, field='status')
        if report.status != 'approved':
            raise WeeklyReportError(
                'Only an approved report can be reopened by a super admin',
                'weekly_report.invalid_status_override', 409, field='status')
        allowed = WEEKLY_REPORT_SUPER_ADMIN_OVERRIDES.get(report.status, [])
        if target not in allowed:
            raise WeeklyReportError(
                'Choose a valid status for this correction',
                'weekly_report.invalid_status_override', 400, field='status')
        if not (reason or '').strip():
            raise WeeklyReportError(
                'A reason is required to reopen an approved report',
                'weekly_report.reason_required', 400, field='review_reason')

        previous = report.status
        previous_approval = {
            'approved_by': report.approved_by,
            'approved_at': report.approved_at.isoformat() if report.approved_at else None,
        }
        report.status = target
        report.approved_by = None
        report.approved_at = None
        report.correction_note = None
        report.rejection_reason = None
        if target == 'under_financial_review':
            report.reviewer_id = actor.id
            report.reviewed_at = datetime.now(timezone.utc)
        elif target == 'returned_for_correction':
            report.correction_note = reason
        elif target == 'rejected':
            report.rejection_reason = reason
            report.rejected_at = datetime.now(timezone.utc)

        self._unwind_forward(report, actor, reason)
        audit('weekly_report_super_admin_status_override', 'weekly_report', report.id,
              previous_value={'status': previous, **previous_approval},
              new_value={'status': target}, user=actor, reason=reason)
        return report

    @staticmethod
    def _parse_declared_amount(value):
        try:
            amount = _dec(value)
        except (InvalidOperation, ValueError, TypeError):
            raise WeeklyReportError('Amount submitted must be a valid number',
                                    'weekly_report.invalid_amount', 400,
                                    field='declared_submitted_amount')
        if amount < 0:
            raise WeeklyReportError('Amount submitted cannot be negative',
                                    'weekly_report.invalid_amount', 400,
                                    field='declared_submitted_amount')
        return amount

    def update_draft(self, report, data, actor):
        if report.status not in ('draft', 'ready_for_submission',
                                 'returned_for_correction', 'late'):
            raise WeeklyReportError(
                'A submitted report is locked; request a correction instead.',
                'weekly_report.locked', 409)
        allowed = {
            'shortage_reason_category': 'shortage_reason_category',
            'shortage_explanation': 'shortage_explanation',
            'surplus_explanation': 'shortage_explanation',
            'expected_resolution_date': 'expected_resolution_date',
            'override_reason': 'override_reason',
            'declared_submitted_amount': 'declared_submitted_amount',
            'submission_funding_source': 'submission_funding_source',
        }
        previous = {}
        for key, attr in allowed.items():
            # An empty string clears optional text fields but never erases a
            # money declaration or its required funding source.
            if key not in data or (key in ('declared_submitted_amount',
                                          'submission_funding_source')
                                   and data.get(key) in (None, '')):
                continue
            previous[attr] = getattr(report, attr)
            value = data.get(key)
            if key == 'expected_resolution_date' and value:
                try:
                    value = date.fromisoformat(str(value))
                except ValueError:
                    raise WeeklyReportError('Invalid expected resolution date',
                                            'weekly_report.invalid_date', 400,
                                            field='expected_resolution_date')
            elif key == 'declared_submitted_amount':
                value = self._parse_declared_amount(value)
            elif key == 'submission_funding_source':
                value = str(value).strip()
                if value not in WEEKLY_SUBMISSION_SOURCES:
                    raise WeeklyReportError(
                        'Funding source must be agent_phone, company or someone_else',
                        'weekly_report.invalid_submission_source', 400,
                        field='submission_funding_source')
            setattr(report, attr, value)
        if previous:
            audit('weekly_report_draft_updated', 'weekly_report', report.id,
                  previous_value=previous,
                  new_value={k: getattr(report, k) for k in previous}, user=actor)
        self.refresh(report, actor)
        return report

    def submit(self, report, data, actor, files=None):
        if report.status in ('approved', 'rejected'):
            raise WeeklyReportError('Report is closed', 'weekly_report.locked', 409)
        if report.status not in ('draft', 'ready_for_submission', 'late',
                                 'returned_for_correction'):
            raise WeeklyReportError('Report cannot be submitted in its current state',
                                    'weekly_report.invalid_transition', 409)
        policy = get_policy()
        if policy['late_policy'] == 'block' and is_late(report.week_start, policy=policy):
            raise WeeklyReportError(
                'Late submissions are blocked by the current reporting policy.',
                'weekly_report.late_blocked', 403)
        if data.get('shortage_reason_category'):
            report.shortage_reason_category = data.get('shortage_reason_category')
        if data.get('shortage_explanation') or data.get('surplus_explanation'):
            # One plain-language explanation field serves both "less than
            # expected" and "more than expected"; the UI labels it for the
            # situation the agent is actually in.
            report.shortage_explanation = (data.get('shortage_explanation')
                                           or data.get('surplus_explanation'))
        if data.get('expected_resolution_date'):
            try:
                report.expected_resolution_date = date.fromisoformat(str(data['expected_resolution_date']))
            except ValueError:
                raise WeeklyReportError('Invalid expected resolution date',
                                        'weekly_report.invalid_date', 400,
                                        field='expected_resolution_date')
        if data.get('declared_submitted_amount') not in (None, ''):
            report.declared_submitted_amount = self._parse_declared_amount(
                data['declared_submitted_amount'])
        if data.get('submission_funding_source') not in (None, ''):
            source = str(data['submission_funding_source']).strip()
            if source not in WEEKLY_SUBMISSION_SOURCES:
                raise WeeklyReportError(
                    'Funding source must be agent_phone, company or someone_else',
                    'weekly_report.invalid_submission_source', 400,
                    field='submission_funding_source')
            report.submission_funding_source = source

        evidence = (files or {}).get('evidence')
        evidence_provided = bool(evidence and evidence.filename)

        # Validate the declaration before writing evidence to disk. A rejected
        # submission must not leave an orphaned file behind.
        calc = self.refresh(report, actor)
        c = calc.get('components', {})
        shortage = _dec(c.get('shortage_amount'))
        declared_shortage = _dec(c.get('declared_shortage_amount'))
        declared_surplus = _dec(c.get('declared_surplus_amount'))
        # A modern submission always carries the declared amount. Older
        # integrations that never declare one keep the reviewed-verification
        # rules, so historical behaviour is unchanged.
        declared = data.get('declared_submitted_amount') not in (None, '') \
            or _dec(report.declared_submitted_amount) > 0
        asking_shortage = declared_shortage if declared else shortage
        if asking_shortage > 0 or declared_surplus > 0:
            if data.get('override_reason'):
                report.override_reason = data['override_reason']
            category_valid = report.shortage_reason_category in SHORTAGE_REASON_CATEGORIES
            explained = bool(category_valid and report.shortage_explanation)
            authorized = bool(report.override_reason and report.override_authorized_by)
            if asking_shortage > 0 and not authorized:
                # The guided agent flow asks one short question and one reason;
                # evidence and a resolution date can still be attached but are
                # no longer a barrier to an honest, explained shortage.
                if not explained:
                    missing = ('shortage_reason_category'
                               if report.shortage_reason_category not in SHORTAGE_REASON_CATEGORIES
                               else 'shortage_explanation')
                    raise WeeklyReportError(
                        'A valid reason and brief explanation are required.',
                        'weekly_report.shortage_explanation', 400, field=missing)
            elif declared_surplus > 0 and not report.shortage_explanation:
                raise WeeklyReportError(
                    'Please confirm or explain the extra amount.',
                    'weekly_report.surplus_explanation', 400,
                    field='shortage_explanation')

        if evidence_provided:
            report.shortage_evidence_path = self._store_evidence(evidence, report, 'shortage')
            report.shortage_evidence_name = evidence.filename[:255]

        # Remember that this submission carried an explicit declaration, even
        # when the amount is zero. Reviewer overlays use that marker so the
        # acknowledged remaining money, not the full expected amount, is what
        # moves into the next week.
        report._declaration_provided = declared
        # Snap the source-of-truth calculation before any workflow mutation.
        calc = self.build_calculation(report)
        calc['status'] = {'name': 'submitted'}
        payload = self._with_statement(calc)
        report.snapshot = _json(payload)
        report.calculation = _json(payload)
        self._apply_calculation(report, payload)
        report.current_version += 1

        if report.status != 'ready_for_submission':
            self.transition(report, 'ready_for_submission', actor,
                            audit_action='weekly_report_marked_ready')
        self.transition(report, 'submitted', actor,
                        reason=data.get('submission_note'),
                        audit_action='weekly_report_submitted')

        # An expense may only be deducted once, permanently.
        for row in payload.get('expenses', []):
            exists = WeeklyReportExpense.query.filter_by(expense_id=row['id']).first()
            if not exists:
                db.session.add(WeeklyReportExpense(
                    report_id=report.id, expense_id=row['id'],
                    amount=_dec(row['amount']), status=row.get('payment_status', 'approved')))

        from .notifications import notify_weekly_reviewers, notify
        message = bilingual('notification.submitted', period=report.period_label,
                            agent=report.employee.full_name if report.employee else 'agent')
        notify_weekly_reviewers(
            report, 'weekly_report_submitted', message,
            related_id=report.id, rule='weekly-report-review')
        if shortage > 0:
            notify_weekly_reviewers(
                report, 'weekly_report_shortage',
                bilingual('notification.shortage', period=report.period_label,
                          amount=f'{shortage:,.0f} RWF'),
                severity='critical', related_id=report.id,
                rule='weekly-report-shortage')
        if report.employee and report.employee.user_id:
            notify(report.employee.user_id, 'weekly_report_submitted_ack',
                   bilingual('notification.submitted_ack', period=report.period_label),
                   related_type='weekly_report', related_id=report.id)
        return report, payload

    def _store_evidence(self, file, report, kind):
        import os
        from werkzeug.utils import secure_filename
        ext = (file.filename.rsplit('.', 1)[-1] or '').lower()
        if ext not in ('pdf', 'png', 'jpg', 'jpeg', 'webp'):
            raise WeeklyReportError('Unsupported evidence file type',
                                    'weekly_report.invalid_evidence', 400,
                                    field='evidence')
        folder = os.path.join(current_app.config['UPLOAD_FOLDER'], 'weekly_reports',
                              str(report.id))
        os.makedirs(folder, exist_ok=True)
        file.seek(0, os.SEEK_END)
        size = file.tell()
        file.seek(0)
        if size > 10 * 1024 * 1024:
            raise WeeklyReportError('Evidence file is too large (max 10 MB)',
                                    'weekly_report.invalid_evidence', 400,
                                    field='evidence')
        name = f'{kind}_{uuid.uuid4().hex}_{secure_filename(file.filename)}'
        file.save(os.path.join(folder, name))
        return f'/uploads/weekly_reports/{report.id}/{name}'

    @staticmethod
    def _require_editable(report):
        if report.status in ('submitted', 'under_financial_review', 'approved', 'rejected'):
            raise WeeklyReportError(
                'This report is locked; request a correction before overriding it.',
                'weekly_report.locked', 409)

    def authorize_shortage_override(self, report, reason, actor):
        self._require_editable(report)
        if not reason:
            raise WeeklyReportError('An override reason is required',
                                    'weekly_report.override_reason_required', 400,
                                    field='override_reason')
        policy = get_policy()
        if not policy['allow_override']:
            raise WeeklyReportError('Overrides are disabled by policy',
                                    'weekly_report.override_disabled', 403)
        previous = report.override_reason
        report.override_reason = reason
        report.override_authorized_by = actor.id
        report.override_authorized_at = datetime.now(timezone.utc)
        audit('weekly_report_shortage_override_authorized', 'weekly_report', report.id,
              previous_value={'override_reason': previous},
              new_value={'override_reason': reason}, user=actor, reason=reason)
        from .notifications import notify_weekly_reviewers
        notify_weekly_reviewers(
            report, 'weekly_override_requested',
            bilingual('notification.override_requested', period=report.period_label),
            severity='warning', related_id=report.id,
            rule='weekly-report-override')
        return report

    def acknowledge_missing_closings(self, report, reason, actor):
        self._require_editable(report)
        if not reason:
            raise WeeklyReportError('A reason is required to override missing closings',
                                    'weekly_report.override_reason_required', 400)
        report.missing_closing_override_reason = reason
        report.missing_closing_override_by = actor.id
        report.missing_closing_override_at = datetime.now(timezone.utc)
        audit('weekly_report_missing_closings_authorized', 'weekly_report', report.id,
              new_value={'reason': reason}, user=actor, reason=reason)
        return report

    def verify_momo(self, report, submission, decision, actor, note=None):
        if report.status not in ('submitted', 'under_financial_review',
                                 'returned_for_correction'):
            raise WeeklyReportError('Money submissions can only be reviewed after submission',
                                    'weekly_report.locked', 409)
        if decision not in ('verified', 'rejected', 'pending'):
            raise WeeklyReportError('Invalid verification decision',
                                    'weekly_report.invalid_decision', 400)
        if report.status == 'submitted':
            self.transition(report, 'under_financial_review', actor,
                            audit_action='weekly_report_review_started')
        previous = {'status': submission.verification_status,
                    'note': submission.verification_note}
        submission.verification_status = decision
        submission.verification_note = note
        submission.verified_by = actor.id
        submission.verified_at = datetime.now(timezone.utc)
        audit(f'weekly_momo_{decision}', 'weekly_momo_submission', submission.id,
              previous_value=previous,
              new_value={'status': decision, 'note': note}, user=actor, reason=note)
        if report.employee and report.employee.user_id:
            from .notifications import notify
            notify(report.employee.user_id, 'weekly_momo_verified',
                   ' / '.join((
                       t('notification.momo_verified', 'en', reference=submission.reference,
                         status=t(f'status.{decision}', 'en')),
                       t('notification.momo_verified', 'rw', reference=submission.reference,
                         status=t(f'status.{decision}', 'rw')),
                   )),
                   related_type='weekly_report', related_id=report.id)
        self.refresh(report, actor)
        return submission

    def add_cost_payment(self, report, data, actor, evidence=None):
        """Record who actually funded an official service cost.

        A ``False`` personal-payment answer is kept for audit but carries zero
        credit. A manual ``True`` answer becomes deductible after a reviewer
        verifies it. When ``auto_personal`` is set, the full official cost is
        recorded from the transaction and the employee's registered details,
        is credited immediately, and is confirmed when the report is approved;
        the agent does not supply payment fields or evidence.
        """
        self._require_editable(report)
        try:
            txn_id = int(data.get('transaction_id'))
        except (TypeError, ValueError):
            raise WeeklyReportError('A transaction is required',
                                    'weekly_report.claim_transaction_required', 400,
                                    field='transaction_id')
        txn = (ServiceTransaction.query
               .filter_by(id=txn_id, employee_id=report.employee_id).first())
        if txn is None or not in_week(txn.transaction_date, report.week_start):
            raise WeeklyReportError('Transaction not found in this reporting week',
                                    'weekly_report.claim_transaction_invalid', 404,
                                    field='transaction_id')

        def claim_error(message, code, field, status=400):
            return WeeklyReportError(message, code, status, field=field,
                                     details={'transaction_id': txn.id})

        company_funded = is_company_funded_service(
            txn.service_name, getattr(txn, 'service', None))
        if OfficialCostPayment.query.filter_by(report_id=report.id,
                                               transaction_id=txn.id).first():
            raise claim_error('This official cost already has a payment claim',
                              'weekly_report.claim_duplicate', 'payment_source', 409)

        calc = self.calculation_view(report)
        source_row = next((r for r in calc.get('transactions', []) if r.get('id') == txn.id), None)
        customer_status = source_row.get('payment_status') if source_row else 'unknown'
        official_cost = _dec(txn.official_cost)
        raw_personal = data.get('personal_payment')
        if isinstance(raw_personal, bool):
            personal = raw_personal
        else:
            personal = str(raw_personal or '').strip().lower() in ('1', 'true', 'yes', 'on')
        auto_personal = str(data.get('auto_personal') or '').strip().lower() in (
            '1', 'true', 'yes', 'on')
        raw_source = str(data.get('payment_source') or '').strip().lower()
        if raw_source not in OFFICIAL_COST_PAYMENT_SOURCES:
            # Old yes/no clients are still accepted: "yes" means personal,
            # "no" used to be indistinguishable between company/other/unpaid.
            raw_source = 'personal' if personal else 'not_paid'
        # The explicit source wins: a company-paid cost can never become a
        # personal credit just because a client sent the legacy boolean.
        personal = raw_source == 'personal'
        if company_funded:
            # Land Document applications are paid by AfriTech Bridge. Confirm
            # the company payer automatically, ignoring any personal answer or
            # evidence an old client may still send.
            raw_source = 'company'
            personal = False

        now = datetime.now(timezone.utc)
        if not personal:
            # Record the exact answer for audit, but never create deductible
            # money from a company, another person or an unpaid cost.
            amount = Decimal('0')
            provider = 'not_applicable'
            reference = f'NA-{txn.id}-{raw_source}'
            sender_phone = None
            paid_at = now
            reference_key = f'not-applicable:{txn.id}:{uuid.uuid4().hex[:8]}'
            evidence_path = evidence_name = content_type = None
            size_bytes = None
        else:
            evidence_path = evidence_name = content_type = None
            size_bytes = None
            if auto_personal:
                # The agent only confirms the payer. Everything else comes from
                # the transaction and the employee record already held here.
                amount = official_cost
                provider = MOMO_PROVIDERS[0]
                reference = f'SELF-{report.id}-{txn.transaction_number}'[:128]
                sender_phone = (report.employee.phone or '').strip() or None
                paid_at = datetime.combine(
                    txn.transaction_date, datetime.min.time().replace(hour=12),
                    tzinfo=business_timezone(report.timezone_name),
                ).astimezone(timezone.utc)
                if not in_week(paid_at, report.week_start, get_policy()):
                    raise claim_error(
                        'Personal payment date must fall within the Sunday–Saturday reporting week',
                        'weekly_report.claim_invalid_date', 'paid_at')
                normalized_sender = ''.join(
                    ch for ch in (sender_phone or '') if ch.isdigit() or ch == '+')
                reference_key = f'{provider}:{reference}:{normalized_sender}'.upper()
                if OfficialCostPayment.query.filter_by(reference_key=reference_key).first():
                    raise claim_error('That personal payment reference already exists',
                                      'weekly_report.claim_duplicate', 'reference', 409)
            else:
                try:
                    amount = _dec(data.get('amount'))
                except Exception:
                    raise claim_error('A valid personally paid amount is required',
                                      'weekly_report.claim_invalid_amount', 'amount')
                if amount <= 0 or amount > official_cost:
                    raise claim_error(
                        f'Personal payment must be greater than zero and at most {official_cost:.2f}',
                        'weekly_report.claim_invalid_amount', 'amount')
                provider = (data.get('provider') or '').strip().lower()
                if provider not in MOMO_PROVIDERS:
                    raise claim_error('Invalid personal payment provider',
                                      'weekly_report.claim_invalid_provider', 'provider')
                reference = (data.get('reference') or '').strip().upper()
                if len(reference) < 4:
                    raise claim_error('A payment reference is required',
                                      'weekly_report.claim_reference_required', 'reference')
                sender_phone = (data.get('sender_phone') or '').strip() or None
                if not sender_phone:
                    raise claim_error('The sender phone used to pay the cost is required',
                                      'weekly_report.claim_sender_required', 'sender_phone')
                paid_raw = data.get('paid_at')
                try:
                    if paid_raw:
                        paid_at = datetime.fromisoformat(str(paid_raw).replace('Z', '+00:00'))
                        if paid_at.tzinfo is None:
                            paid_at = paid_at.replace(
                                tzinfo=business_timezone(report.timezone_name)).astimezone(timezone.utc)
                    else:
                        paid_at = now
                except ValueError:
                    raise claim_error('Invalid payment date/time',
                                      'weekly_report.claim_invalid_date', 'paid_at')
                if not in_week(paid_at, report.week_start, get_policy()):
                    raise claim_error(
                        'Personal payment date must fall within the Sunday–Saturday reporting week',
                        'weekly_report.claim_invalid_date', 'paid_at')
                normalized_sender = ''.join(ch for ch in sender_phone if ch.isdigit() or ch == '+')
                reference_key = f'{provider}:{reference}:{normalized_sender}'.upper()
                if OfficialCostPayment.query.filter_by(reference_key=reference_key).first():
                    raise claim_error('That personal payment reference already exists',
                                      'weekly_report.claim_duplicate', 'reference', 409)
                if evidence is None or not getattr(evidence, 'filename', None):
                    raise claim_error('Evidence is required for a personal cost payment',
                                      'weekly_report.claim_evidence_required', 'evidence')
                evidence_path = self._store_evidence(evidence, report, 'official_cost')
                evidence_name = evidence.filename[:255]
                content_type = evidence.mimetype
                size_bytes = os.path.getsize(
                    os.path.join(current_app.config['UPLOAD_FOLDER'],
                                 evidence_path.replace('/uploads/', '')))

        claim = OfficialCostPayment(
            report_id=report.id, transaction_id=txn.id, employee_id=report.employee_id,
            reference_key=reference_key, official_cost=official_cost,
            customer_payment_status=customer_status, payment_source=raw_source,
            personal_payment=personal,
            auto_personal=bool(personal and auto_personal),
            amount=amount, is_partial=bool(personal and amount < official_cost),
            provider=provider, reference=reference, paid_at=paid_at,
            sender_phone=sender_phone, evidence_path=evidence_path,
            evidence_name=evidence_name, content_type=content_type,
            size_bytes=size_bytes,
            notes=data.get('notes') or (
                'Auto-recorded from the transaction and employee profile'
                if auto_personal else None),
            verification_status='pending', created_by=actor.id)
        db.session.add(claim)
        try:
            db.session.flush()
        except Exception:
            db.session.rollback()
            # A concurrent duplicate can fail only after the file was written;
            # do not leave an unreferenced evidence file behind.
            if evidence_path:
                try:
                    os.remove(os.path.join(current_app.config['UPLOAD_FOLDER'],
                                           evidence_path.replace('/uploads/', '')))
                except OSError:
                    pass
            raise WeeklyReportError('Duplicate or invalid official cost payment claim',
                                    'weekly_report.claim_duplicate', 409)
        audit('weekly_cost_payment_submitted', 'weekly_official_cost_payment', claim.id,
              new_value={'transaction_id': txn.id, 'amount': _str(amount),
                         'personal_payment': personal,
                         'auto_company_funded': company_funded,
                         'auto_personal': auto_personal}, user=actor)
        if personal:
            from .notifications import notify_weekly_reviewers
            notify_weekly_reviewers(
                report, 'weekly_cost_payment_submitted',
                bilingual('notification.cost_payment_submitted',
                          reference=reference, period=report.period_label),
                related_id=report.id, rule='weekly-report-cost-payment')
        self.refresh(report, actor)
        return claim

    def delete_cost_payment(self, report, claim, actor):
        self._require_editable(report)
        previous = claim.to_dict()
        audit('weekly_cost_payment_deleted', 'weekly_official_cost_payment', claim.id,
              previous_value=previous, user=actor)
        db.session.delete(claim)
        self.refresh(report, actor)
        return claim

    def verify_cost_payment(self, report, claim, decision, actor, note=None):
        if report.status not in ('submitted', 'under_financial_review',
                                 'returned_for_correction'):
            raise WeeklyReportError('Cost payments can only be reviewed after submission',
                                    'weekly_report.locked', 409)
        if decision not in COST_PAYMENT_VERIFICATION_STATUSES:
            raise WeeklyReportError('Invalid cost payment decision',
                                    'weekly_report.invalid_decision', 400)
        txn = claim.transaction
        if decision == 'verified' and is_company_funded_service(
                getattr(txn, 'service_name', None), getattr(txn, 'service', None)):
            raise WeeklyReportError(
                'Land Document official costs are paid by AfriTech Bridge and cannot be verified as agent-funded',
                'weekly_report.claim_not_personal', 409)
        if decision == 'verified' and not claim.personal_payment:
            raise WeeklyReportError(
                'A cost not paid from the agent’s own funds cannot be verified for deduction',
                'weekly_report.claim_not_personal', 409)
        if decision == 'rejected' and not (note or '').strip():
            raise WeeklyReportError('A rejection reason is required',
                                    'weekly_report.claim_reason_required', 400)
        if report.status == 'submitted':
            self.transition(report, 'under_financial_review', actor,
                            audit_action='weekly_report_review_started')
        previous = {'status': claim.verification_status, 'note': claim.verification_note}
        claim.verification_status = decision
        claim.verification_note = note
        claim.verified_by = actor.id
        claim.verified_at = datetime.now(timezone.utc)
        audit(f'weekly_cost_payment_{decision}', 'weekly_official_cost_payment', claim.id,
              previous_value=previous,
              new_value={'status': decision, 'note': note}, user=actor, reason=note)
        if report.employee and report.employee.user_id:
            from .notifications import notify
            notify(report.employee.user_id, 'weekly_cost_payment_verified',
                   ' / '.join((
                       t('notification.cost_payment_verified', 'en',
                         reference=claim.reference, status=t(f'status.{decision}', 'en')),
                       t('notification.cost_payment_verified', 'rw',
                         reference=claim.reference, status=t(f'status.{decision}', 'rw')),
                   )), related_type='weekly_report', related_id=report.id)
        self.refresh(report, actor)
        return claim

    def add_adjustment(self, report, data, actor):
        if report.status not in ('submitted', 'under_financial_review',
                                 'returned_for_correction'):
            raise WeeklyReportError('Adjustments require a submitted report',
                                    'weekly_report.locked', 409)
        kind = data.get('kind')
        if kind not in ADJUSTMENT_KINDS:
            raise WeeklyReportError('Invalid adjustment kind',
                                    'weekly_report.invalid_adjustment', 400,
                                    field='kind')
        reason = (data.get('reason') or '').strip()
        if len(reason) < 5:
            raise WeeklyReportError('A documented adjustment reason is required',
                                    'weekly_report.reason_required', 400,
                                    field='reason')
        try:
            original = _dec(data.get('original_amount'))
            adjusted = _dec(data.get('adjusted_amount'))
        except Exception:
            raise WeeklyReportError('Invalid adjustment amount',
                                    'weekly_report.invalid_amount', 400,
                                    field='original_amount')
        if original < 0 or adjusted < 0:
            raise WeeklyReportError(
                'Adjustment amounts cannot be negative',
                'weekly_report.invalid_amount', 400,
                field='original_amount' if original < 0 else 'adjusted_amount')
        adjustment = WeeklyReportAdjustment(
            report_id=report.id, kind=kind, label=data.get('label'),
            original_amount=original, adjusted_amount=adjusted,
            reason=reason, actor_id=actor.id)
        db.session.add(adjustment)
        db.session.flush()

        if kind in ('outstanding_correction', 'outstanding_waiver'):
            delta = adjusted - original
            if kind == 'outstanding_waiver':
                delta = -abs(adjusted if adjusted else original)
            allocation = OutstandingAllocation(
                employee_id=report.employee_id, report_id=report.id,
                reference_key=f'{kind}:{adjustment.id}', kind=kind,
                amount=delta, reason=reason, actor_id=actor.id)
            db.session.add(allocation)
            # The refresh below derives the projected closing balance from the
            # allocation history, so do not mutate it here as well.

        audit('weekly_report_adjustment_recorded', 'weekly_report_adjustment', adjustment.id,
              new_value=adjustment.to_dict(), user=actor, reason=reason)
        self.refresh(report, actor)
        return adjustment

    def request_correction(self, report, reason, actor):
        self.transition(report, 'returned_for_correction', actor, reason=reason)
        if report.employee and report.employee.user_id:
            from .notifications import notify
            notify(report.employee.user_id, 'weekly_report_returned',
                   bilingual('notification.returned', period=report.period_label),
                   severity='warning', related_type='weekly_report', related_id=report.id)
        return report

    def decide(self, report, decision, actor, reason=None):
        if report.status == 'submitted':
            self.transition(report, 'under_financial_review', actor,
                            audit_action='weekly_report_review_started')
        if decision == 'approve':
            self.transition(report, 'approved', actor, reason=reason)
            # Guided own-funds answers were deducted when the agent answered.
            # Approval is their final confirmation; manual claims still need an
            # explicit reviewer decision and are never changed here.
            for claim in report.cost_payment_claims:
                txn = claim.transaction
                if (not is_auto_personal(claim)
                        or claim.verification_status != 'pending'
                        or not claim.personal_payment
                        or is_company_funded_service(
                            getattr(txn, 'service_name', None),
                            getattr(txn, 'service', None))):
                    continue
                previous = {'status': claim.verification_status,
                            'note': claim.verification_note}
                claim.verification_status = 'verified'
                claim.verification_note = bilingual('ui.label.costAutoApproved')
                claim.verified_by = actor.id
                claim.verified_at = datetime.now(timezone.utc)
                audit('weekly_cost_payment_confirmed_on_approval',
                      'weekly_official_cost_payment', claim.id,
                      previous_value=previous,
                      new_value={'status': 'verified',
                                 'note': claim.verification_note}, user=actor)
            calc = self.refresh(report, actor)
            c = calc.get('components', {})
            # Expected remittance already includes the opening balance. Once
            # approved, the declared remaining balance becomes the authoritative
            # opening balance of the next report.
            report.closing_outstanding = _dec(c.get('closing_outstanding'))
            report.approved_by = actor.id
            report.approved_at = datetime.now(timezone.utc)
            if report.snapshot:
                payload = _loads(report.snapshot)
                if payload.get('components'):
                    payload['components']['closing_outstanding'] = _str(report.closing_outstanding)
                    report.snapshot = _json(payload)
            audit('weekly_report_approved', 'weekly_report', report.id,
                  new_value={'closing_outstanding': _str(report.closing_outstanding)},
                  user=actor, reason=reason)
            # Approval is the moment the shortage becomes authoritative. Push
            # it into an already-generated next week instead of waiting for
            # that week's generation, which may have happened earlier.
            self._reconcile_forward(report, actor)
            if report.employee and report.employee.user_id:
                from .notifications import notify
                notify(report.employee.user_id, 'weekly_report_approved',
                       bilingual('notification.approved', period=report.period_label),
                       related_type='weekly_report', related_id=report.id)
        elif decision == 'reject':
            if not (reason or '').strip():
                raise WeeklyReportError('A rejection reason is required',
                                        'weekly_report.reason_required', 400,
                                        field='review_reason')
            self.transition(report, 'rejected', actor, reason=reason)
            if report.employee and report.employee.user_id:
                from .notifications import notify
                notify(report.employee.user_id, 'weekly_report_rejected',
                       bilingual('notification.rejected', period=report.period_label),
                       severity='critical', related_type='weekly_report', related_id=report.id)
        else:
            raise WeeklyReportError('Invalid review decision',
                                    'weekly_report.invalid_decision', 400)
        return report

    # ── serialized detail ──────────────────────────────────────────────────

    def calculation_view(self, report):
        """Return the current calculation without writing it back to the DB."""
        if report.snapshot:
            return self.apply_overlays(_loads(report.snapshot), report)
        payload = self.build_calculation(report)
        payload['status'] = {'name': report.status}
        return payload

    def agent_summary(self, report, calc=None):
        """One plain-language data contract for the guided Service Agent task.

        Only already-authoritative figures are reshaped here; no arithmetic is
        duplicated in the browser and no claim can clear a verified shortage.
        """
        calc = calc or self.calculation_view(report)
        c = calc.get('components', {})
        claim_by_txn = {}
        for claim in calc.get('official_cost_payments', []):
            claim_by_txn.setdefault(claim.get('transaction_id'), claim)

        cost_rows = []
        source_totals = {key: Decimal('0') for key in OFFICIAL_COST_PAYMENT_SOURCES}
        for row in calc.get('transactions', []):
            cost = _dec(row.get('official_cost'))
            if cost <= 0:
                continue
            claim = claim_by_txn.get(row.get('id')) or {}
            company_funded = bool(row.get('company_funded')) or is_company_funded_service(
                row.get('service_name'))
            source = (claim.get('payment_source')
                      or row.get('official_cost_payment_source') or 'not_paid')
            if source not in source_totals:
                source = 'not_paid'
            if company_funded:
                # Section 2 confirms this payer automatically: AfriTech Bridge
                # funds Land Document costs, so the agent never owes a credit.
                source = 'company'
            creditable = not company_funded and has_personal_cost_credit(claim)
            claimed_amount = _dec(claim.get('amount')) if not company_funded else Decimal('0')
            credit = claimed_amount if creditable and source == 'personal' else Decimal('0')
            if source == 'personal':
                source_totals['personal'] += credit
            else:
                source_totals[source] += cost
            cost_rows.append({
                'transaction_id': row.get('id'),
                'transaction_number': row.get('transaction_number'),
                'service_name': row.get('service_name'),
                'company_funded': company_funded,
                'auto_company_funded': company_funded,
                'date': row.get('date'),
                'official_cost': _str(cost),
                'customer_payment_status': row.get('payment_status'),
                'payment_source': source,
                'claim_id': claim.get('id'),
                'claimed_amount': _str(claimed_amount),
                'is_partial': bool(claim.get('is_partial')),
                'auto_personal': is_auto_personal(claim),
                'verification_status': claim.get('verification_status') or 'not_claimed',
                'verified_amount': _str(credit),
                'provider': claim.get('provider'),
                'reference': claim.get('reference'),
                'paid_at': claim.get('paid_at'),
                'evidence_name': claim.get('evidence_name'),
                'notes': claim.get('notes'),
                'verification_note': claim.get('verification_note'),
            })

        declared = _dec(c.get('declared_submitted_amount'))
        expected = _dec(c.get('expected_remittance'))
        status = report.status
        return {
            'status': status,
            'editable': status in ('draft', 'ready_for_submission', 'late',
                                   'returned_for_correction'),
            'week_start': report.week_start.isoformat(),
            'week_end': report.week_end.isoformat(),
            'due_at': report.due_at.isoformat() if report.due_at else None,
            'period_label': report.period_label,
            'transaction_count': int(calc.get('transaction_count') or 0),
            'eligible_transaction_count': int(calc.get('eligible_transaction_count') or 0),
            'total_collected': _str(c.get('eligible_collections')),
            'official_costs_total': _str(c.get('service_costs')),
            'previous_outstanding': _str(c.get('opening_outstanding')),
            'personal_paid_verified': _str(sum(
                (_dec(r['verified_amount']) for r in cost_rows
                 if r['verification_status'] == 'verified'), Decimal('0'))),
            # A guided own-funds answer is already in `expected_amount`, but it
            # only becomes Verified when the whole report is approved.
            'personal_paid_applied': _str(sum(
                (_dec(r['verified_amount']) for r in cost_rows
                 if r['auto_personal'] and r['verification_status'] == 'pending'),
                Decimal('0'))),
            'personal_paid_pending': _str(sum(
                (_dec(r['claimed_amount']) for r in cost_rows
                 if r['payment_source'] == 'personal'
                 and r['verification_status'] == 'pending'
                 and not r['auto_personal']), Decimal('0'))),
            'company_paid': _str(source_totals['company']),
            'someone_else_paid': _str(source_totals['someone_else']),
            'not_paid': _str(source_totals['not_paid']),
            # The total is deliberately explicit: money to submit includes the
            # outstanding balance carried from the previous approved week.
            'week_expected_amount': _str(c.get('week_expected_amount')),
            'previous_outstanding': _str(c.get('opening_outstanding')),
            'total_expected_amount': _str(c.get('total_expected_amount')),
            'money_to_submit': _str(c.get('money_to_submit')),
            # Kept for older screens; it is the same authoritative total.
            'expected_amount': _str(expected),
            'declared_amount': _str(declared),
            'remaining_after_declaration': _str(c.get('remaining_after_declaration')),
            'remaining_after_verification': _str(c.get('remaining_after_verification')),
            'carry_forward_amount': _str(c.get('carry_forward_amount')),
            'submission_funding_source': c.get('submission_funding_source')
            or report.submission_funding_source,
            'agent_reported_submitted': _str(c.get('agent_reported_submitted')),
            'verified_submitted': _str(c.get('verified_submitted')),
            'declared_shortage': _str(c.get('declared_shortage_amount')
                                      or max(Decimal('0'), expected - declared)),
            'declared_surplus': _str(c.get('declared_surplus_amount')
                                     or max(Decimal('0'), declared - expected)),
            'verified_shortage': _str(c.get('shortage_amount')),
            'verified_surplus': _str(c.get('surplus_amount')),
            'shortage_reason_category': report.shortage_reason_category,
            'shortage_explanation': report.shortage_explanation,
            'expected_resolution_date': report.expected_resolution_date.isoformat()
            if report.expected_resolution_date else None,
            'shortage_evidence_name': report.shortage_evidence_name,
            'is_late': bool(report.is_late),
            'official_costs': cost_rows,
            'momo_submissions': calc.get('momo_submissions', []),
            'shortage_reason_categories': AGENT_SHORTAGE_REASON_CATEGORIES,
            'official_cost_payment_sources': OFFICIAL_COST_PAYMENT_SOURCES,
        }

    def detail(self, report, actor=None, refresh=False):
        if refresh:
            calc = self.refresh(report, actor)
        else:
            calc = self.calculation_view(report)
        payload = dict(report.to_dict())
        # A GET must be read-only: expose the freshly derived overlay values in
        # the response without mutating the persisted row or its snapshot.
        amounts = (
            'opening_outstanding', 'eligible_collections', 'service_costs',
            'authorized_receipts', 'verified_provider_payments',
            'approved_collection_expenses', 'authorized_refunds', 'other_outflows',
            'commission_retained', 'expected_remittance', 'agent_reported_submitted',
            'verified_submitted', 'declared_submitted_amount',
            'shortage_amount', 'surplus_amount',
            'commission_earned', 'closing_outstanding',
            'week_expected_amount', 'total_expected_amount', 'money_to_submit',
            'remaining_after_declaration', 'remaining_after_verification',
            'carry_forward_amount',
        )
        components = calc.get('components', {})
        for key in amounts:
            if key in components:
                payload[key] = float(_dec(components[key]))
        payload['calculation'] = calc
        payload['summary'] = self.agent_summary(report, calc)
        payload['momo_submissions'] = [m.to_dict() for m in report.momo_submissions]
        payload['cost_payment_claims'] = [c.to_dict() for c in report.cost_payment_claims]
        payload['adjustments'] = [a.to_dict() for a in report.adjustments]
        payload['allocations'] = [a.to_dict() for a in report.allocations]
        payload['allowed_transitions'] = WEEKLY_REPORT_TRANSITIONS.get(report.status, [])
        if self._is_super_admin(actor) and report.status == 'approved':
            payload['allowed_super_admin_transitions'] = list(
                WEEKLY_REPORT_SUPER_ADMIN_OVERRIDES.get(report.status, []))
        return payload

    def statement_rows(self, report, lang='en'):
        # Read-only and authoritative: draft exports use live source records,
        # locked exports use the snapshot plus reviewer overlays.
        calc = self.calculation_view(report)
        rows = []
        for row in calc.get('statement', []):
            rows.append({
                'item': row['item'],
                'label': t(row['key'], lang),
                'value': row['value'],
            })
        return rows, calc
