import os
from datetime import date, datetime, timezone

from flask import Blueprint, request, jsonify, current_app

from ..extensions import db
from ..models import Expense
from ..models.finance import EXPENSE_PAYERS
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
    from .helpers import required
    missing = required(data, 'amount', 'category', 'description')
    if missing:
        return json_error(f'Missing: {", ".join(missing)}')
    try:
        amount = float(data['amount'])
        if amount < 0:
            raise ValueError
    except Exception:
        return json_error('Invalid amount', field='amount')

    paid_by = str(data.get('paid_by') or '').strip().lower() or None
    if paid_by is not None and paid_by not in EXPENSE_PAYERS:
        return json_error('Paid by must be either agent or company', 400,
                          code='expense.invalid_payer', field='paid_by')

    try:
        expense_date = date.fromisoformat(data['expense_date']) if data.get('expense_date') else date.today()
    except (TypeError, ValueError):
        return json_error('Invalid expense date (expected YYYY-MM-DD)', 400,
                          code='expense.invalid_date', field='expense_date')

    exp = Expense(
        amount=amount,
        category=data['category'],
        description=data['description'],
        expense_date=expense_date,
        payment_method_id=data.get('payment_method_id') or None,
        submitted_by=current_user().id,
        status='pending',
        paid_by=paid_by,
        branch_id=data.get('branch_id'),
        notes=data.get('notes'),
    )
    if 'receipt' in request.files:
        try:
            exp.receipt_path = save_receipt(request.files['receipt'])
        except ValueError as e:
            return json_error(str(e))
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
    # override is audited separately.
    is_admin = bool(getattr(user, 'is_super_admin', False)) or \
        'super_admin' in (getattr(user, 'role_codes', None) or [])
    admin_override = exp.status in ('approved', 'paid') and is_admin
    if exp.status not in ('pending', 'rejected') and not admin_override:
        return json_error('Expense already processed', 400,
                          code='expense.already_processed', field='status')

    new_paid_by = data.get('paid_by')
    if new_paid_by is not None:
        new_paid_by = str(new_paid_by).strip().lower() or None
        if new_paid_by is not None and new_paid_by not in EXPENSE_PAYERS:
            return json_error('Paid by must be either agent or company', 400,
                              code='expense.invalid_payer', field='paid_by')
    payer_changed = new_paid_by is not None and new_paid_by != exp.paid_by

    decision = data.get('decision', 'approved')
    valid = ('approved', 'rejected', 'paid')
    if admin_override and decision == exp.status and not payer_changed:
        return json_error('Choose a different status for this expense', 400,
                          code='expense.invalid_status_override', field='decision')
    if decision not in valid:
        return json_error('Decision must be approved, rejected or paid', 400,
                          code='expense.invalid_decision', field='decision')

    reason = data.get('reason')
    if reason is not None:
        reason = str(reason).strip()
        if len(reason) > 500:
            return json_error('Reason must be 500 characters or fewer', 400,
                              code='expense.invalid_reason', field='reason')
    if admin_override and not reason:
        return json_error('A reason is required to change an approved or paid expense', 400,
                          code='expense.reason_required', field='reason')

    prev = exp.to_dict()
    exp.status = decision
    if new_paid_by is not None:
        exp.paid_by = new_paid_by
    exp.approved_by = user.id
    exp.approved_at = datetime.now(timezone.utc)
    note = str(data['notes']).strip() if data.get('notes') else ''
    if note:
        exp.notes = (exp.notes or '') + f' [{decision}] {note}'
    if admin_override:
        exp.notes = (exp.notes or '') + f' [status override] {reason}'
    if exp.notes and len(exp.notes) > 500:
        exp.notes = exp.notes[-500:]
    db.session.commit()
    audit(f'expense_{decision}', 'expense', exp.id, prev, exp.to_dict())
    if admin_override:
        audit('expense_super_admin_status_override', 'expense', exp.id,
              previous_value={'status': prev['status'], 'paid_by': prev.get('paid_by')},
              new_value={'status': decision, 'paid_by': exp.paid_by}, reason=reason)
    return jsonify({'message': f'Expense {decision}', 'expense': exp.to_dict()})