"""Expense lifecycle regressions: normal review and super-admin corrections."""
from datetime import date


def _create_expense(client, headers, *, amount=12000, notes='Agent paid the supplier',
                    paid_by='agent'):
    r = client.post('/api/expenses', headers=headers, json={
        'amount': amount,
        'category': 'supplies',
        'description': 'Cleaning supplies',
        'expense_date': date.today().isoformat(),
        'paid_by': paid_by,
        'notes': notes,
    })
    assert r.status_code == 201, r.get_data(as_text=True)
    return r.get_json()['expense']


def _approve(client, headers, expense_id, decision='approved', **extra):
    return client.post(f'/api/expenses/{expense_id}/approve',
                       headers=headers, json={'decision': decision, **extra})


class TestExpenseStatusPermissions:
    def test_manager_can_approve_pending_expense(self, client, agent_hdr, manager_hdr):
        expense = _create_expense(client, agent_hdr)
        assert expense['status'] == 'pending'

        r = _approve(client, manager_hdr, expense['id'])
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()['expense']
        assert body['status'] == 'approved'
        assert body['approved_by'] is not None
        assert body['paid_by'] == 'agent'

    def test_manager_cannot_change_an_approved_expense(self, client, agent_hdr, manager_hdr):
        expense = _create_expense(client, agent_hdr)
        assert _approve(client, manager_hdr, expense['id']).status_code == 200

        r = _approve(client, manager_hdr, expense['id'], decision='paid',
                     reason='Trying to correct it')
        assert r.status_code == 400
        body = r.get_json()
        assert body['code'] == 'expense.already_processed'
        assert body['field'] == 'status'
        assert 'already processed' in body['error'].lower()

        current = client.get(f"/api/expenses/{expense['id']}", headers=manager_hdr)
        assert current.get_json()['expense']['status'] == 'approved'


class TestSuperAdminExpenseOverride:
    def test_admin_can_mark_an_approved_expense_paid_with_reason(self, client,
                                                                  agent_hdr,
                                                                  manager_hdr,
                                                                  admin_hdr):
        from app.models import AuditLog

        expense = _create_expense(client, agent_hdr)
        assert _approve(client, manager_hdr, expense['id']).status_code == 200

        r = _approve(client, admin_hdr, expense['id'], decision='paid',
                     reason='Afritech paid the supplier directly')
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()['expense']
        assert body['status'] == 'paid'
        assert 'Afritech paid the supplier directly' in (body['notes'] or '')

        log = AuditLog.query.filter_by(
            action='expense_super_admin_status_override', entity='expense',
            entity_id=str(expense['id'])).first()
        assert log is not None
        assert log.reason == 'Afritech paid the supplier directly'

    def test_admin_can_reject_an_approved_expense(self, client, agent_hdr,
                                                  manager_hdr, admin_hdr):
        expense = _create_expense(client, agent_hdr)
        assert _approve(client, manager_hdr, expense['id']).status_code == 200

        r = _approve(client, admin_hdr, expense['id'], decision='rejected',
                     reason='Approved against the wrong payment source')
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()['expense']
        assert body['status'] == 'rejected'

    def test_admin_can_reopen_a_paid_expense(self, client, agent_hdr,
                                             manager_hdr, admin_hdr):
        expense = _create_expense(client, agent_hdr)
        assert _approve(client, manager_hdr, expense['id'],
                        decision='paid').status_code == 200

        r = _approve(client, admin_hdr, expense['id'], decision='approved',
                     reason='The paid marker was recorded by mistake')
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()['expense']
        assert body['status'] == 'approved'

    def test_admin_can_correct_the_payer_on_a_paid_expense(
            self, client, agent_hdr, manager_hdr, admin_hdr):
        expense = _create_expense(client, agent_hdr, paid_by='agent')
        assert _approve(client, manager_hdr, expense['id'],
                        decision='paid').status_code == 200

        r = _approve(client, admin_hdr, expense['id'], decision='paid',
                     paid_by='company',
                     reason='Afritech Bridge paid this supplier directly')
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()['expense']
        assert body['status'] == 'paid'
        assert body['paid_by'] == 'company'

    def test_manager_cannot_change_a_paid_expense(self, client, agent_hdr,
                                                  manager_hdr):
        expense = _create_expense(client, agent_hdr)
        assert _approve(client, manager_hdr, expense['id'],
                        decision='paid').status_code == 200

        r = _approve(client, manager_hdr, expense['id'], decision='approved',
                     reason='Trying to reopen it')
        assert r.status_code == 400
        assert r.get_json()['code'] == 'expense.already_processed'

    def test_admin_override_requires_a_reason(self, client, agent_hdr,
                                              manager_hdr, admin_hdr):
        expense = _create_expense(client, agent_hdr)
        assert _approve(client, manager_hdr, expense['id']).status_code == 200

        for payload in ({'decision': 'paid'},
                        {'decision': 'paid', 'reason': '   '}):
            r = client.post(f"/api/expenses/{expense['id']}/approve",
                            headers=admin_hdr, json=payload)
            assert r.status_code == 400
            body = r.get_json()
            assert body['code'] == 'expense.reason_required'
            assert body['field'] == 'reason'
            assert 'reason' in body['error'].lower()

        current = client.get(f"/api/expenses/{expense['id']}", headers=admin_hdr)
        assert current.get_json()['expense']['status'] == 'approved'

    def test_admin_can_correct_the_payer_without_changing_approved_status(
            self, client, agent_hdr, manager_hdr, admin_hdr):
        expense = _create_expense(client, agent_hdr, paid_by='agent')
        assert _approve(client, manager_hdr, expense['id']).status_code == 200

        r = _approve(client, admin_hdr, expense['id'], decision='approved',
                     paid_by='company',
                     reason='Afritech Bridge paid this supplier directly')
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()['expense']
        assert body['status'] == 'approved'
        assert body['paid_by'] == 'company'

    def test_admin_cannot_choose_the_current_status(self, client, agent_hdr,
                                                    manager_hdr, admin_hdr):
        expense = _create_expense(client, agent_hdr)
        assert _approve(client, manager_hdr, expense['id']).status_code == 200

        r = _approve(client, admin_hdr, expense['id'], decision='approved',
                     reason='No actual change')
        assert r.status_code == 400
        body = r.get_json()
        assert body['code'] == 'expense.invalid_status_override'
        assert body['field'] == 'decision'
        assert 'different status' in body['error'].lower()

    def test_invalid_payer_is_rejected(self, client, agent_hdr):
        r = client.post('/api/expenses', headers=agent_hdr, json={
            'amount': 1000, 'category': 'supplies', 'description': 'Bad payer',
            'expense_date': date.today().isoformat(), 'paid_by': 'someone',
        })
        assert r.status_code == 400
        body = r.get_json()
        assert body['code'] == 'expense.invalid_payer'
        assert body['field'] == 'paid_by'


class TestExpenseModificationRequests:
    def test_manager_can_request_a_modification_with_a_reason(
            self, client, agent_hdr, manager_hdr):
        from app.models import AuditLog

        expense = _create_expense(client, agent_hdr)
        r = _approve(client, manager_hdr, expense['id'],
                     decision='correction_requested',
                     reason='Attach the receipt and correct the amount')
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()['expense']
        assert body['status'] == 'correction_requested'
        assert body['correction_note'] == 'Attach the receipt and correct the amount'
        assert 'Attach the receipt' in (body['notes'] or '')

        log = AuditLog.query.filter_by(
            action='expense_correction_requested', entity='expense',
            entity_id=str(expense['id'])).first()
        assert log is not None
        assert log.reason == 'Attach the receipt and correct the amount'

    def test_modification_request_requires_a_reason(
            self, client, agent_hdr, manager_hdr):
        expense = _create_expense(client, agent_hdr)
        r = _approve(client, manager_hdr, expense['id'],
                     decision='correction_requested')
        assert r.status_code == 400
        body = r.get_json()
        assert body['code'] == 'expense.reason_required'
        assert body['field'] == 'reason'
        assert client.get(f"/api/expenses/{expense['id']}",
                          headers=manager_hdr).get_json()['expense']['status'] == 'pending'

    def test_submitter_can_edit_and_resubmit_after_a_request(
            self, client, agent_hdr, manager_hdr):
        from app.models import AuditLog

        expense = _create_expense(client, agent_hdr)
        assert _approve(client, manager_hdr, expense['id'],
                        decision='correction_requested',
                        reason='Please correct the amount').status_code == 200

        r = client.put(f"/api/expenses/{expense['id']}", headers=agent_hdr, json={
            'amount': 15000,
            'category': 'transport',
            'description': 'Corrected transport cost',
            'expense_date': date.today().isoformat(),
            'paid_by': 'company',
            'notes': 'Updated after review',
        })
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()['expense']
        assert body['status'] == 'pending'
        assert body['amount'] == 15000
        assert body['category'] == 'transport'
        assert body['description'] == 'Corrected transport cost'
        assert body['paid_by'] == 'company'
        assert body['correction_note'] == 'Please correct the amount'
        assert body['approved_by'] is None
        assert 'resubmitted' in r.get_json()['message'].lower()

        assert AuditLog.query.filter_by(
            action='expense_resubmitted', entity='expense',
            entity_id=str(expense['id'])).first() is not None

    def test_only_the_submitter_can_edit(self, client, agent_hdr, admin_hdr):
        expense = _create_expense(client, agent_hdr)
        assert _approve(client, admin_hdr, expense['id'],
                        decision='correction_requested',
                        reason='Please correct the amount').status_code == 200

        r = client.put(f"/api/expenses/{expense['id']}", headers=admin_hdr, json={
            'amount': 999, 'category': 'supplies', 'description': 'Not mine',
            'expense_date': date.today().isoformat(), 'paid_by': 'agent',
        })
        assert r.status_code == 403
        body = r.get_json()
        assert body['code'] == 'expense.not_submitter'
        assert body['field'] == 'submitted_by'

    def test_approved_and_paid_expenses_stay_locked_to_submitter(
            self, client, agent_hdr, manager_hdr):
        for decision in ('approved', 'paid'):
            expense = _create_expense(client, agent_hdr)
            assert _approve(client, manager_hdr, expense['id'],
                            decision=decision).status_code == 200

            r = client.put(f"/api/expenses/{expense['id']}", headers=agent_hdr, json={
                'amount': 999, 'category': 'supplies', 'description': 'Too late',
                'expense_date': date.today().isoformat(), 'paid_by': 'agent',
            })
            assert r.status_code == 400
            body = r.get_json()
            assert body['code'] == 'expense.not_editable'
            assert body['field'] == 'status'

    def test_admin_can_request_modification_on_a_paid_expense(
            self, client, agent_hdr, manager_hdr, admin_hdr):
        from app.models import AuditLog

        expense = _create_expense(client, agent_hdr)
        assert _approve(client, manager_hdr, expense['id'],
                        decision='paid').status_code == 200

        r = _approve(client, admin_hdr, expense['id'],
                     decision='correction_requested',
                     reason='The supplier was paid by Afritech Bridge')
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()['expense']
        assert body['status'] == 'correction_requested'
        assert body['correction_note'] == 'The supplier was paid by Afritech Bridge'
        assert AuditLog.query.filter_by(
            action='expense_super_admin_status_override', entity='expense',
            entity_id=str(expense['id'])).first() is not None
