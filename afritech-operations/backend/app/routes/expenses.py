import os
from datetime import date, datetime, timezone

from flask import Blueprint, request, jsonify, current_app

from ..extensions import db
from ..models import Expense
from ..models.finance import EXPENSE_EDITABLE_STATUSES, EXPENSE_PAYERS
from ..auth.auth import require_permission, require_any_permission, current_user, current_employee
from ..services.audit import audit
from ..services.notifications import notify_by_roles, notify
from .helpers import json_error, parse_json, paginate, paginate_response

bp = Blueprint('expenses', __name__, url_prefix='/api/expenses')

ALLOWED_UPLOAD_EXT = {'png', 'jpg', 'jpeg', 'pdf', 'webp'}


def save_receipt(file):
    if not file or file.filename == '':
        return None
    ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
    if ext not in ALLOWED_UPLOAD_EXT:
        raise ValueError('Unsupported file type')
    folder = os.path.join(current_app.config['UPLOAD_FOLDER'], 'expenses')
    os.makedirs(folder, exist_ok=True)
    fname = f"exp{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_{file.filename.replace(' ', '_')}"
    path = os.path.join(folder, fname)
    file.save(path)
    return f'/uploads/{os.path.basename(folder)}/{fname}'


def _expense_payload(data, *, require_paid_by=False):
    """Validate submitter-editable fields and return (values, error_response)."""
    try:
        amount = float(data.get('amount'))
        if amount < 0:
            raise ValueError
    except (TypeError, ValueError):
        return None, json_error('Invalid amount', 400,
                                code='expense.invalid_amount', field='amount')

    category = str(data.get('category') or '').strip()
    if not category:
        return None, json_error('Category is required', 400,
                                code='expense.category_required', field='category')
    description = str(data.get('description') or '').strip()
    if not description:
        return None, json_error('Description is required', 400,
                                code='expense.description_required', field='description')

    paid_by = str(data.get('paid_by') or '').strip().lower() or None
    if require_paid_by and not paid_by:
        return None, json_error('Choose who paid this expense', 400,
                                code='expense.paid_by_required', field='paid_by')
    if paid_by is not None and paid_by not in EXPENSE_PAYERS:
        return None, json_error('Paid by must be either agent or company', 400,
                                code='expense.invalid_payer', field='paid_by')

    try:
        expense_date = (date.fromisoformat(data['expense_date'])
                        if data.get('expense_date') else date.today())
    except (TypeError, ValueError):
        return None, json_error('Invalid expense date (expected YYYY-MM-DD)', 400,
                                code='expense.invalid_date', field='expense_date')

    payment_method_id = data.get('payment_method_id') or None
    if payment_method_id:
        try:
            payment_method_id = int(payment_method_id)
        except (TypeError, ValueError):
            return None, json_error('Invalid payment method', 400,
                                    code='expense.invalid_payment_method',
                                    field='payment_method_id')

    return {
        'amount': amount,
        'category': category,
        'description': description,
        'expense_date': expense_date,
        'payment_method_id': payment_method_id,
        'paid_by': paid_by,
        'notes': str(data.get('notes') or '').strip() or None,
    }, None


@bp.get('')
@require_any_permission('expenses.view', 'expenses.create')
def list_expenses():
    user = current_user()
    q = Expense.query
    if not user.has_permission('expenses.view'):
        emp = current_employee()
        if emp and emp.user_id:
            q = q.filter_by(submitted_by=user.id)
        else:
            q = q.filter(db.text('1 = 0'))
    status = request.args.get('status')
    category = request.args.get('category')
    start = request.args.get('start')
    end = request.args.get('end')
    if status:
        q = q.filter_by(status=status)
    if category:
        q = q.filter_by(category=category)
    if start:
        q = q.filter(Expense.expense_date >= date.fromisoformat(start))
    if end:
        q = q.filter(Expense.expense_date <= date.fromisoformat(end))
    p = paginate(q.order_by(Expense.created_at.desc()))
    return paginate_response([e.to_dict() for e in p.items], p)


@bp.post('')
@require_permission('expenses.create')
def create_expense():
    data = parse_json() or request.form.to_dict()
    if 'receipt' in request.files:
        data.pop('receipt', None)
    values, error = _expense_payload(data)
    if error:
        return error

    exp = Expense(
        amount=values['amount'],
        category=values['category'],
        description=values['description'],
        expense_date=values['expense_date'],
        payment_method_id=values['payment_method_id'],
        submitted_by=current_user().id,
        status='pending',
        paid_by=values['paid_by'],
        branch_id=data.get('branch_id'),
        notes=values['notes'],
    )
    if 'receipt' in request.files:
        try:
            exp.receipt_path = save_receipt(request.files['receipt'])
        except ValueError as e:
            return json_error(str(e), 400, code='expense.invalid_receipt', field='receipt')
    db.session.add(exp)
    db.session.commit()
    audit('expense_created', 'expense', exp.id, new_value=exp.to_dict())
    notify_by_roles(['manager', 'super_admin', 'accountant'], 'expense_approval',
                    f'Expense awaiting approval: {exp.category} {exp.amount:,.0f} RWF.',
                    severity='warning', related_type='expense', related_id=exp.id, rule='expense-approval')
    return jsonify({'message': 'Expense submitted', 'expense': exp.to_dict()}), 201


@bp.get('/<int:expense_id>')
@require_any_permission('expenses.view', 'expenses.approve', 'expenses.create')
def get_expense(expense_id):
    exp = Expense.query.get(expense_id)
    if not exp:
        return json_error('Expense not found', 404)
    user = current_user()
    if not user.has_permission('expenses.view') and exp.submitted_by != user.id:
        return json_error('You do not have permission to view this expense', 403)
    return jsonify({'expense': exp.to_dict()})


@bp.route('/<int:expense_id>', methods=['PUT', 'PATCH'])
@require_permission('expenses.create')
def update_expense(expense_id):
    """Let the submitter correct an expense while it is still their task."""
    exp = Expense.query.get(expense_id)
    if not exp:
        return json_error('Expense not found', 404)

    user = current_user()
    if exp.submitted_by != user.id:
        return json_error('Only the submitter can edit this expense', 403,
                          code='expense.not_submitter', field='submitted_by')
    if exp.status not in EXPENSE_EDITABLE_STATUSES:
        return json_error('This expense can no longer be edited', 400,
                          code='expense.not_editable', field='status',
                          details={'status': exp.status})

    data = parse_json() or request.form.to_dict()
    if 'receipt' in request.files:
        data.pop('receipt', None)
    values, error = _expense_payload(data, require_paid_by=True)
    if error:
        return error

    resubmitted = exp.status == 'correction_requested'
    prev = exp.to_dict()
    for key, value in values.items():
        setattr(exp, key, value)
    if 'receipt' in request.files:
        try:
            exp.receipt_path = save_receipt(request.files['receipt'])
        except ValueError as e:
            return json_error(str(e), 400, code='expense.invalid_receipt', field='receipt')
    if resubmitted:
        exp.status = 'pending'
        exp.approved_by = None
        exp.approved_at = None
        # Keep correction_note visible to the reviewer on the next pass.
    db.session.commit()
    audit('expense_updated', 'expense', exp.id, prev, exp.to_dict(),
          reason='Resubmitted after a modification request' if resubmitted else None)
    if resubmitted:
        audit('expense_resubmitted', 'expense', exp.id, prev, exp.to_dict(),
              reason=exp.correction_note)
        notify_by_roles(['manager', 'super_admin', 'accountant'], 'expense_approval',
                        f'Expense resubmitted for review: {exp.category} '
                        f'{float(exp.amount):,.0f} RWF.',
                        severity='warning', related_type='expense', related_id=exp.id,
                        rule='expense-approval')
    return jsonify({
        'message': 'Expense resubmitted for review' if resubmitted else 'Expense updated',
        'expense': exp.to_dict(),
    })


@bp.post('/<int:expense_id>/approve')
@require_permission('expenses.approve')
def approve_expense(expense_id):
    data = parse_json()
    exp = Expense.query.get(expense_id)
    if not exp:
        return json_error('Expense not found', 404)

    user = current_user()
    # Approved/paid are terminal for reviewers. A super admin may correct a
    # mistake in either reviewed state, but the reason is mandatory and the
    # override is audited separately. A correction request reopens the expense
    # for its submitter and is never a financial approval.
    is_admin = bool(getattr(user, 'is_super_admin', False)) or \
        'super_admin' in (getattr(user, 'role_codes', None) or [])
    admin_override = exp.status in ('approved', 'paid') and is_admin
    if exp.status not in ('pending', 'rejected', 'correction_requested') and not admin_override:
        return json_error('Expense already processed', 400,
                          code='expense.already_processed', field='status',
                          details={'status': exp.status})

    new_paid_by = data.get('paid_by')
    if new_paid_by is not None:
        new_paid_by = str(new_paid_by).strip().lower() or None
        if new_paid_by is not None and new_paid_by not in EXPENSE_PAYERS:
            return json_error('Paid by must be either agent or company', 400,
                              code='expense.invalid_payer', field='paid_by')
    payer_changed = new_paid_by is not None and new_paid_by != exp.paid_by

    decision = str(data.get('decision', 'approved')).strip().lower()
    valid = ('approved', 'paid', 'rejected', 'correction_requested')
    if admin_override and decision == exp.status and not payer_changed:
        return json_error('Choose a different status for this expense', 400,
                          code='expense.invalid_status_override', field='decision')
    if decision not in valid:
        return json_error('Decision must be approved, paid, rejected or correction_requested', 400,
                          code='expense.invalid_decision', field='decision',
                          details={'valid': valid})

    reason = data.get('reason')
    if reason is not None:
        reason = str(reason).strip()
        if len(reason) > 500:
            return json_error('Reason must be 500 characters or fewer', 400,
                              code='expense.invalid_reason', field='reason')
    if decision == 'correction_requested' and not reason:
        return json_error('A reason is required to request a modification', 400,
                          code='expense.reason_required', field='reason')
    if admin_override and not reason:
        return json_error('A reason is required to change an approved or paid expense', 400,
                          code='expense.reason_required', field='reason')

    prev = exp.to_dict()
    exp.status = decision
    if new_paid_by is not None:
        exp.paid_by = new_paid_by
    if decision == 'correction_requested':
        exp.correction_note = reason
        exp.approved_by = None
        exp.approved_at = None
    else:
        exp.correction_note = None
        exp.approved_by = user.id
        exp.approved_at = datetime.now(timezone.utc)
    note = str(data['notes']).strip() if data.get('notes') else ''
    if note:
        exp.notes = (exp.notes or '') + f' [{decision}] {note}'
    if decision == 'correction_requested':
        exp.notes = (exp.notes or '') + f' [modification requested] {reason}'
    elif admin_override:
        exp.notes = (exp.notes or '') + f' [status override] {reason}'
    if exp.notes and len(exp.notes) > 500:
        exp.notes = exp.notes[-500:]
    db.session.commit()
    action = ('expense_correction_requested' if decision == 'correction_requested'
              else f'expense_{decision}')
    audit(action, 'expense', exp.id, prev, exp.to_dict(), reason=reason)
    if admin_override:
        audit('expense_super_admin_status_override', 'expense', exp.id,
              previous_value={'status': prev['status'], 'paid_by': prev.get('paid_by')},
              new_value={'status': decision, 'paid_by': exp.paid_by}, reason=reason)
    if decision == 'correction_requested':
        notify(exp.submitted_by, 'expense_correction_requested',
               f'Modification requested for your expense: {exp.category} '
               f'{float(exp.amount):,.0f} RWF.',
               severity='warning', related_type='expense', related_id=exp.id)
    message = ('Modification requested' if decision == 'correction_requested'
               else f'Expense {decision}')
    return jsonify({'message': message, 'expense': exp.to_dict()})