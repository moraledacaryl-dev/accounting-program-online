"""Fictional Daily Cash submit/owner review -> provisional Ice Cream evidence."""
import copy
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.api import parent_ice_cream_source as transport
from app.api.integrations_pos_review import cashflow
from app.core.business_clock import business_today
from app.db.database import Base
from app.models.entities import (
    ExternalEmployeeReference,
    FinancialAccount,
    MoneyTransaction,
    TaxonomyNode,
    User,
)
from app.models.reception_payment import ReceptionPaymentObservation
from app.schemas.cashflow import CashflowActionPayload
from app.services import daily_cash_lane as lane
from app.services import ice_cream_manual_evidence as evidence
from app.services.cashflow_service import reverse_money_transaction


@pytest.fixture
def ctx(monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    scope = {
        'accounts': {
            'cafe_till': {'id': 21, 'code': 'FICT-CAFE', 'type': 'cash_drawer'},
            'bar_till': {'id': 22, 'code': 'FICT-BAR', 'type': 'cash_drawer'},
        },
        'categories': {
            'ice_cream_sales': {'id': 31, 'module': 'other_income', 'category': 'Fictional Ice Cream',
                                'bucket': 'Manual Sales', 'item': 'Ice Cream receipt'},
            'donations': {'id': 32, 'module': 'other_income', 'category': 'Fictional Donations',
                          'bucket': 'Manual Sales', 'item': 'Donation receipt'},
        },
        'staff': {
            '11': {'username': 'fictional-cafe', 'staff_id': '101', 'department': 'Cafe',
                   'accounts': {'cafe_till': ['ice_cream_sales', 'donations']}},
        },
        'reviewers': {'1': 'fictional-owner'},
    }
    monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON', json.dumps(scope))
    monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_ENABLED', 'true')
    with Session(engine) as db:
        db.add_all([
            User(id=1, username='fictional-owner', role='owner', is_active=True, hashed_password='fixture'),
            User(id=11, username='fictional-cafe', role='staff', is_active=True, hashed_password='fixture'),
            FinancialAccount(id=21, code='FICT-CAFE', name='Fictional Café Till', account_type='cash_drawer',
                             currency='PHP', is_active=True, requires_daily_reconciliation=True,
                             requires_physical_count=True, current_balance=100, opening_balance=100),
            FinancialAccount(id=22, code='FICT-BAR', name='Fictional Bar Till', account_type='cash_drawer',
                             currency='PHP', is_active=True, requires_daily_reconciliation=True,
                             requires_physical_count=True, current_balance=0, opening_balance=0),
            TaxonomyNode(id=31, module_slug='other_income', module_name='Other Income', category='Fictional Ice Cream',
                         bucket='Manual Sales', item='Ice Cream receipt', is_active=True),
            TaxonomyNode(id=32, module_slug='other_income', module_name='Other Income', category='Fictional Donations',
                         bucket='Manual Sales', item='Donation receipt', is_active=True),
            ExternalEmployeeReference(external_source=lane.STAFF_SOURCE, source_staff_id='101',
                                      employee_code='FICT101', active=True, department='Cafe'),
        ])
        db.commit()
    yield engine, scope, date.fromisoformat(business_today())
    engine.dispose()


def submit(ctx, *, ref='FICT-ICE-1', amount='50.00', category='ice_cream_sales', review='approve'):
    engine, scope, day = ctx
    with Session(engine) as db:
        staff = db.get(User, 11)
        payload = lane.EntryInput(
            business_date=day.isoformat(), account='cafe_till', category=category, amount=Decimal(amount),
            receipt_no=ref, note='Original fictional cash receipt',
        )
        result = lane.submit(db, scope, staff, payload)
        if result['status'] == 'pending_approval' and review:
            result = lane.owner_review(db, scope, db.get(User, 1), result['id'], lane.ReviewInput(
                decision=review, receipt_no=ref, amount=Decimal(amount), reason='Original receipt independently checked',
            ))
        return result


def read(ctx, *, day=None, pin=None, prior=None):
    engine, scope, original_day = ctx
    queries = []

    def capture(connection, cursor, statement, *args):
        queries.append(statement)

    event.listen(engine, 'before_cursor_execute', capture)
    try:
        with Session(engine) as db:
            result = evidence.read_approved_receipts(db, day=day or original_day,
                expected_scope_sha256=pin or evidence.configuration_revision(scope),
                expected_receipt_set_sha256=prior)
    finally:
        event.remove(engine, 'before_cursor_execute', capture)
    assert all(sql.lstrip().upper().startswith('SELECT') for sql in queries)
    return result


def test_independent_reviewed_receipts_are_not_complete_day_or_drawer_total(ctx):
    assert read(ctx) is None
    first = submit(ctx, review=None)
    assert first['status'] == 'pending_approval' and read(ctx) is None
    approved = submit(ctx)
    assert approved['id'] == first['id'] and approved['status'] == 'approved'
    assert submit(ctx)['id'] == first['id']
    assert submit(ctx, ref='FICT-ICE-2', amount='24.50')['status'] == 'approved'
    # Legitimate unrelated receipts use the same physical Café drawer.
    other = submit(ctx, ref='FICT-DONATION-1', amount='500.00', category='donations')
    with Session(ctx[0]) as db:
        saved = db.get(MoneyTransaction, approved['id'])
        original = lane.prior_review(saved)['ice_cream_receipt']
        assert original == lane.ice_cream_review_snapshot(saved)
        assert original['version'] == 1 and original['amount_centavos'] == 5000
        assert original['receipt_sha256'] == saved.external_id
        assert 'ice_cream_receipt' not in lane.prior_review(db.get(MoneyTransaction, other['id']))
    engine, _, day = ctx
    with Session(engine) as db:
        # The shared till can also hold real non-Ice-Cream POS/Café receipts;
        # an unrelated mapped amount is not part of the category evidence.
        db.add(MoneyTransaction(transaction_date=day.isoformat(), direction='in', financial_account_id=21,
            module='pos', category='POS Drawer', subcategory='cash_sale', amount=99,
            payment_method='cash', reference_no='FICT-OTHER-CAFE', status='posted'))
        db.commit()
    result = read(ctx)
    assert result['coverage'] == 'reviewed_ice_cream_manual_cash_receipts'
    assert result['source'] == 'daily_cash_staff' and result['complete'] is False
    assert (result['receipt_count'], result['recorded_cash_centavos']) == (2, 7450)
    assert result['business_date'] == day.isoformat()
    assert 'FICT-' not in json.dumps(result) and 'fictional-' not in json.dumps(result)
    assert read(ctx, prior=result['receipt_set_sha256'])['receipt_set_sha256'] == result['receipt_set_sha256']
    with Session(engine) as db:
        assert db.get(FinancialAccount, 21).current_balance == 674.50
        assert len(db.scalars(select(MoneyTransaction)).all()) == 4


@pytest.mark.parametrize('kind', ['pending', 'cancelled'])
def test_unresolved_or_cancelled_category_record_holds_entire_source(ctx, kind):
    submit(ctx)
    submit(ctx, ref='FICT-ICE-2', review='reject' if kind == 'cancelled' else None)
    assert read(ctx) is None


@pytest.mark.parametrize('kind', ['wrong_day', 'wrong_pin', 'disabled', 'changed_grant', 'multiple_cash_accounts'])
def test_exclusive_named_current_day_scope_required(ctx, monkeypatch, kind):
    submit(ctx)
    _, scope, day = ctx
    changed = copy.deepcopy(scope)
    if kind == 'wrong_day':
        assert read(ctx, day=day - timedelta(days=1)) is None
    elif kind == 'wrong_pin':
        assert read(ctx, pin='a' * 64) is None
    elif kind == 'disabled':
        monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_ENABLED', 'false')
        assert read(ctx) is None
    else:
        if kind == 'changed_grant':
            changed['staff']['11']['staff_id'] = '999'
        else:
            changed['staff']['11']['accounts']['bar_till'] = ['ice_cream_sales']
        monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON', json.dumps(changed))
        # Even if a stale caller supplied the changed pin, actual identity or
        # exclusive Café-Till category assignment must still prove.
        assert read(ctx, pin=evidence.configuration_revision(changed)) is None


def test_independent_approval_binds_original_amount_before_any_source_read(ctx, monkeypatch):
    bind_transport(ctx, monkeypatch)
    first = submit(ctx)
    with Session(ctx[0]) as db:
        row = db.get(MoneyTransaction, first['id'])
        # Fictional corrupt ledger amount before the first aggregate read; a
        # reviewer has not independently checked this changed amount.
        row.amount = 55
        db.commit()
    assert aggregate_read(ctx)[0] == 503
    assert read(ctx) is None


def test_legacy_approval_without_amount_proof_is_unavailable_not_zero(ctx, monkeypatch):
    bind_transport(ctx, monkeypatch)
    first = submit(ctx)
    with Session(ctx[0]) as db:
        row = db.get(MoneyTransaction, first['id'])
        review = lane.prior_review(row)
        # Simulate the exact old approval shape (no invented backfill).
        review.pop('ice_cream_receipt', None)
        row.notes = row.notes.splitlines()[0] + '\nApproved: Daily cash review ' + evidence._canonical(review)
        db.commit()
        before = row.notes
    assert aggregate_read(ctx)[0] == 503
    assert read(ctx) is None
    with Session(ctx[0]) as db:
        assert db.get(MoneyTransaction, first['id']).notes == before


@pytest.mark.parametrize('changed', ['amount_centavos', 'transaction_id', 'version', 'submission_sha256'])
def test_invalid_approval_snapshot_holds_all_recorded_receipts(ctx, monkeypatch, changed):
    bind_transport(ctx, monkeypatch)
    first = submit(ctx)
    submit(ctx, ref='FICT-ICE-2', amount='24.50')
    with Session(ctx[0]) as db:
        row = db.get(MoneyTransaction, first['id'])
        review = lane.prior_review(row)
        receipt = review['ice_cream_receipt']
        receipt[changed] = {'amount_centavos': 5500, 'transaction_id': row.id + 1,
                            'version': True, 'submission_sha256': 'a' * 64}[changed]
        row.notes = row.notes.splitlines()[0] + '\nApproved: Daily cash review ' + evidence._canonical(review)
        db.commit()
    assert aggregate_read(ctx)[0] == 503


def test_same_receipt_set_pin_holds_changed_or_additional_record(ctx):
    first = submit(ctx)
    old = read(ctx)['receipt_set_sha256']
    with Session(ctx[0]) as db:
        row = db.get(MoneyTransaction, first['id'])
        row.amount = 55  # fictional corrupted current data; guarded lane cannot make this edit
        db.commit()
    assert read(ctx, prior=old) is None


@pytest.mark.parametrize('kind', [
    'mapping_drift', 'wrong_account', 'wrong_tender', 'wrong_direction', 'reversed',
    'raw_reference_changed', 'malformed_marker', 'extra_audit_line', 'wrong_reviewer',
    'future_approval', 'stale_capture', 'staff_deactivated', 'inactive_category', 'duplicate_taxonomy',
    'alias_grant_mapping', 'other_source_same_taxonomy', 'manual_marker_wrong_taxonomy',
    'linked_refund_other_date', 'zero_amount',
])
def test_conflicting_ledger_or_approval_holds_all(ctx, monkeypatch, kind):
    first = submit(ctx)
    engine, scope, day = ctx
    with Session(engine) as db:
        row = db.get(MoneyTransaction, first['id'])
        if kind == 'mapping_drift':
            row.module = 'restaurant'
        elif kind == 'wrong_account':
            row.financial_account_id = 22
        elif kind == 'wrong_tender':
            row.payment_method = 'gcash'
        elif kind == 'wrong_direction':
            row.direction = 'out'
        elif kind == 'reversed':
            row.is_reversed = True
        elif kind == 'raw_reference_changed':
            row.reference_no = 'FICT-CHANGED'
        elif kind == 'malformed_marker':
            row.notes = 'broken'
        elif kind == 'extra_audit_line':
            row.notes += '\nUnexpected edit'
        elif kind == 'wrong_reviewer':
            row.approved_by = 'fictional-cafe'
        elif kind == 'future_approval':
            review = lane.prior_review(row)
            review['reviewed_at'] = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
            row.notes = row.notes.splitlines()[0] + '\nApproved: Daily cash review ' + evidence._canonical(review)
        elif kind == 'stale_capture':
            row.transaction_at = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        elif kind == 'staff_deactivated':
            db.get(User, 11).is_active = False
        elif kind == 'inactive_category':
            db.get(TaxonomyNode, 31).is_active = False
        elif kind == 'duplicate_taxonomy':
            db.add(TaxonomyNode(module_slug=row.module, module_name='Duplicate', category=row.category,
                bucket=row.subcategory, item=row.level3_item, is_active=True))
        elif kind == 'alias_grant_mapping':
            changed = copy.deepcopy(scope)
            changed['categories']['donations'] = {**changed['categories']['ice_cream_sales'], 'id': 32}
            monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON', json.dumps(changed))
            db.get(TaxonomyNode, 32).category = row.category
            db.get(TaxonomyNode, 32).bucket = row.subcategory
            db.get(TaxonomyNode, 32).item = row.level3_item
        elif kind == 'other_source_same_taxonomy':
            db.add(MoneyTransaction(transaction_date=day.isoformat(), direction='in', financial_account_id=21,
                module=row.module, category=row.category, subcategory=row.subcategory, level3_item=row.level3_item,
                amount=25, payment_method='cash', reference_no='FICT-POS-MIX', status='posted', external_source='pos'))
        elif kind == 'manual_marker_wrong_taxonomy':
            row.category = 'Unmapped'
        elif kind == 'linked_refund_other_date':
            db.add(MoneyTransaction(transaction_date=(day + timedelta(days=1)).isoformat(), direction='out',
                financial_account_id=21, amount=25, payment_method='cash', reference_no='FICT-REFUND',
                status='posted', reversed_from_id=row.id))
        elif kind == 'zero_amount':
            row.amount = 0
        db.commit()
    assert read(ctx, pin=evidence.configuration_revision(changed) if kind == 'alias_grant_mapping' else None) is None


def test_actual_canonical_reversal_is_not_an_inferred_net_zero(ctx):
    receipt = submit(ctx)
    engine, _, day = ctx
    assert read(ctx)
    with Session(engine) as db:
        result = reverse_money_transaction(db, receipt['id'],
            CashflowActionPayload(action_date=day.isoformat(), reason='Fictional reversal'), username='fictional-owner')
        assert result['original']['status'] == 'reversed'
        assert db.get(FinancialAccount, 21).current_balance == 100
    assert read(ctx) is None


def test_real_pos_review_intake_reference_twin_holds_manual_receipt(ctx):
    submit(ctx)
    engine, _, day = ctx
    with Session(engine) as db:
        review = cashflow({
            'direction': 'in', 'amount': 50, 'financial_account_id': 21,
            'transaction_date': day.isoformat(), 'module': 'restaurant',
            'category': 'POS Drawer', 'subcategory': 'cash_sale', 'payment_method': 'cash',
            'reference_no': 'FICT.ICE/1', 'external_id': 'fictional-pos-movement', 'external_source': 'dedicated_pos_cloud',
            'linked_record_id': 900, 'linked_record_type': 'pos_cash_movement', 'auto_post_accounting': False,
        }, db, None)
        assert review['status'] == 'ready_for_review'
    assert read(ctx) is None


def test_online_observation_and_normalized_money_reference_hold(ctx):
    submit(ctx)
    engine, _, day = ctx
    with Session(engine) as db:
        db.add(ReceptionPaymentObservation(actor_id=11, canonical_staff_id='101', actor_display_name='Fictional Café',
            request_key='00000000-0000-4000-8000-000000000001', payload_hash='FICT-ONLINE',
            business_date=day, method='gcash', amount=Decimal('50.00'), issuer_receipt_no='FICT ICE 1',
            normalized_receipt_no='FICTICE1', online_reference='FICT-ONLINE', normalized_online_reference='FICTONLINE',
            status='unconfirmed', revision=1))
        db.commit()
    assert read(ctx) is None
    with Session(engine) as db:
        for obs in db.scalars(select(ReceptionPaymentObservation)).all():
            db.delete(obs)
        db.add(MoneyTransaction(transaction_date=day.isoformat(), direction='in', financial_account_id=22,
            amount=50, payment_method='cash', reference_no='FICT.ICE/1', status='posted'))
        db.commit()
    assert read(ctx) is None


def test_stale_read_or_existing_transaction_fails_closed(ctx, monkeypatch):
    submit(ctx)
    started = datetime.now(timezone.utc)
    moments = iter([started, started + timedelta(minutes=3)])
    monkeypatch.setattr(evidence, '_moment', lambda: next(moments))
    assert read(ctx) is None
    monkeypatch.setattr(evidence, '_moment', lambda: datetime.now(timezone.utc))
    engine, scope, day = ctx
    with Session(engine) as db:
        db.scalars(select(MoneyTransaction)).all()
        assert evidence.read_approved_receipts(db, day=day,
            expected_scope_sha256=evidence.configuration_revision(scope)) is None


PRIVATE_KEY = 'Fict-IceCream-7S4vH1pC8xT2aL5nR9zK3uB'


def bind_transport(ctx, monkeypatch):
    monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_SOURCE_ENABLED', 'true')
    monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_PROPERTY_ID', '253718')
    monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_SCOPE_SHA256', evidence.configuration_revision(ctx[1]))
    monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_KEY', PRIVATE_KEY)


def ice_request(*, key=PRIVATE_KEY, peer='127.0.0.1', forwarded=False, query=b'', duplicate=False):
    headers = [(b'x-parent-ice-cream-key', key.encode())] if key else []
    if duplicate:
        headers *= 2
    if forwarded:
        headers.append((b'x-real-ip', b'127.0.0.1'))
    return Request({'type': 'http', 'method': 'GET', 'scheme': 'http',
                    'path': '/api/integrations/reception/parent-ice-cream-receipts',
                    'query_string': query, 'headers': headers, 'client': (peer, 1234),
                    'server': ('127.0.0.1', 8000)})


def aggregate_read(ctx, request=None):
    statements = []
    def capture(connection, cursor, statement, *args):
        statements.append(statement)
    event.listen(ctx[0], 'before_cursor_execute', capture)
    try:
        with Session(ctx[0]) as db:
            response = transport.parent_ice_cream(request or ice_request(), db)
    finally:
        event.remove(ctx[0], 'before_cursor_execute', capture)
    assert all(sql.lstrip().upper().startswith('SELECT') for sql in statements)
    assert response.headers['cache-control'] == 'private, no-store'
    return response.status_code, json.loads(response.body)


def test_actual_reviewed_manual_receipt_private_source(ctx, monkeypatch):
    bind_transport(ctx, monkeypatch)
    assert aggregate_read(ctx)[0] == 503  # no-data is not a zero
    submit(ctx, review=None)
    assert aggregate_read(ctx)[0] == 503
    submit(ctx)
    submit(ctx, ref='FICT-ICE-2', amount='24.50')
    submit(ctx, ref='FICT-CAFE-OTHER', amount='500.00', category='donations')
    code, data = aggregate_read(ctx)
    exact = read(ctx)
    assert code == 200
    assert {k: v for k, v in data.items() if k != 'observed_at'} == {
        **{k: v for k, v in exact.items() if k != 'observed_at'},
        'property_id': '253718', 'currency': 'PHP',
    }
    assert data['receipt_count'] == 2 and data['recorded_cash_centavos'] == 7450
    assert data['complete'] is False and data['source'] == 'daily_cash_staff'
    assert 'FICT-' not in json.dumps(data) and 'fictional-' not in json.dumps(data)
    prior = data['receipt_set_sha256']
    monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_RECEIPT_SET_SHA256', prior)
    assert aggregate_read(ctx)[1]['receipt_set_sha256'] == prior
    submit(ctx, ref='FICT-ICE-3', amount='10.00')
    assert aggregate_read(ctx)[0] == 503  # pinned snapshot must not change
    monkeypatch.delenv('ACCOUNTING_PARENT_ICE_CREAM_RECEIPT_SET_SHA256')
    next_code, updated = aggregate_read(ctx)
    assert next_code == 200 and updated['receipt_set_sha256'] != prior
    assert (updated['receipt_count'], updated['recorded_cash_centavos']) == (3, 8450)


def test_private_ice_cream_source_denies_public_forwarded_wrong_duplicate_and_aliased_keys(ctx, monkeypatch):
    bind_transport(ctx, monkeypatch)
    for req, expected in [(ice_request(peer='192.0.2.1'), 404), (ice_request(forwarded=True), 404),
                          (ice_request(query=b'date=2026-01-01'), 404),
                          (ice_request(key='wrong'), 401), (ice_request(key=None), 401),
                          (ice_request(duplicate=True), 401)]:
        assert aggregate_read(ctx, req)[0] == expected
    monkeypatch.setenv('ACCOUNTING_PARENT_CHILLER_KEY', PRIVATE_KEY)
    assert aggregate_read(ctx)[0] == 503
    monkeypatch.delenv('ACCOUNTING_PARENT_CHILLER_KEY')
    monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_SOURCE_ENABLED', 'false')
    assert aggregate_read(ctx)[0] == 404


@pytest.mark.parametrize('case', ['wrong_property', 'wrong_scope', 'wrong_set', 'invalid_set', 'stale', 'future',
                                  'complete_claim', 'unexpected_detail', 'wrong_source', 'zero', 'wrong_day'])
def test_invalid_ice_cream_aggregate_holds_entire_source(ctx, monkeypatch, case):
    bind_transport(ctx, monkeypatch)
    submit(ctx)
    exact = read(ctx)
    if case == 'wrong_property':
        monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_PROPERTY_ID', 'other')
    elif case == 'wrong_scope':
        monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_SCOPE_SHA256', 'a' * 64)
    elif case in ('wrong_set', 'invalid_set'):
        monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_RECEIPT_SET_SHA256', 'b' * 64 if case == 'wrong_set' else 'x')
    else:
        if case == 'stale':
            exact['observed_at'] = (evidence._moment() - timedelta(minutes=3)).isoformat()
        elif case == 'future':
            exact['observed_at'] = (evidence._moment() + timedelta(minutes=1)).isoformat()
        elif case == 'complete_claim':
            exact['complete'] = True
        elif case == 'unexpected_detail':
            exact['receipt_no'] = 'FICT-PRIVATE'
        elif case == 'wrong_source':
            exact['source'] = 'pos'
        elif case == 'zero':
            exact['recorded_cash_centavos'] = 0
        elif case == 'wrong_day':
            exact['business_date'] = (ctx[2] - timedelta(days=1)).isoformat()
        monkeypatch.setattr(evidence, 'read_approved_receipts', lambda *a, **k: exact)
    code, body = aggregate_read(ctx)
    assert code == 503 and set(body) == {'detail'}
