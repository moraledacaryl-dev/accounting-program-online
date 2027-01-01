"""Fictional receipt and role evidence through the real Accounting routes."""
import json
from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import api_router, deps
from app.core.settings import settings
from app.db.database import Base, get_db
from app.models.entities import (
    AuditEvent, CashReconciliation, FinancialAccount, IntegrationReviewItem, JournalEntry, MoneyTransaction, User,
)

ROUTE = '/api/integrations/pos-review/reconciliation'
DAY = '2026-10-08'
WIRE = {
    'financial_account_id': 42, 'reconciliation_date': DAY, 'shift_name': 'SES-FX-20261008-01',
    'actual_counted': 25.5, 'status': 'counted', 'counted_by': 'Dedicated POS',
    'notes': 'Expected 0.0 / variance 25.5 / mode verified',
    'lines': [{'line_label': 'Coins', 'amount': 25.5, 'notes': None, 'sort_order': 0}],
}


@pytest.fixture
def ctx(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for i, role in enumerate(('pos_integration', 'owner', 'staff', 'admin'), start=1):
            db.add(User(id=i, role=role, username=settings.integration_username if i == 1 else f'fixture-{i}',
                        hashed_password='fixture', is_active=True, must_change_password=False))
        for i in (42, 43):
            db.add(FinancialAccount(id=i, name=f'Fixture {i}', code=f'FX{i}', currency='PHP',
                                    account_type='cash_drawer', is_active=True))
        db.commit()
        state = {'actor': 1}
        app = FastAPI()
        app.include_router(api_router, prefix='/api')
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[deps.get_current_user] = lambda: db.get(User, state['actor'])
        # Even a service login with a generic review privilege cannot certify its own receipt.
        monkeypatch.setattr(deps, 'get_user_permission_keys', lambda _, u: (
            {'cashflow.view', 'review_inbox.act'} if u.id == 1 else set()))
        with TestClient(app) as client:
            yield db, state, client
    engine.dispose()


def send(client):
    response = client.post(ROUTE, json=WIRE)
    assert response.status_code == 200, response.text
    return response.json()


def test_authentication_receipt_review_and_replay(ctx):
    db, state, client = ctx
    original = send(client)
    proof = original['register_close_receipt']
    assert proof['review_state'] == 'ready_for_review' and proof['owner_review_recorded'] is None
    assert proof['source_event_id'] == 'pos:register_reconciliation:' + WIRE['shift_name']
    assert proof['currency_at_intake'] == 'PHP' and proof['pos_event_uuid'] is None
    assert send(client)['id'] == original['id']
    accept = f"/api/integration-review/{original['id']}/accept"
    assert client.post(accept, json={'transaction_date': DAY}).status_code == 400
    state['actor'] = 3
    assert client.post(ROUTE, json=WIRE).status_code == 403
    assert client.post(accept, json={'transaction_date': DAY}).status_code == 403
    state['actor'] = 2
    assert client.post(accept, json={'transaction_date': '2026-10-09'}).status_code == 400
    assert client.post(accept, json={'transaction_date': DAY, 'account_id': 43}).status_code == 400
    assert client.post(accept, json={'transaction_date': DAY}).status_code == 200
    state['actor'] = 1
    db.get(User, 2).role = 'staff'
    db.commit()
    reviewed = send(client)['register_close_receipt']
    assert reviewed['review_state'] == 'accepted' and reviewed['owner_review_recorded'] is True
    assert reviewed['cash_posting'] == 'unverified' and reviewed['reviewer_staff_id'] is None
    assert db.query(AuditEvent).filter_by(action='intake_validated').one().user_id == 1
    decision = db.query(AuditEvent).filter_by(action='accepted').one()
    assert decision.user_id == 2 and json.loads(decision.after_json)['register_close']['role'] == 'owner'
    assert db.query(IntegrationReviewItem).count() == 1
    assert all(db.query(model).count() == 0 for model in (MoneyTransaction, CashReconciliation, JournalEntry))


def test_legacy_audit_cannot_gain_attribution_on_retry(ctx):
    db, state, client = ctx
    first = send(client)
    state['actor'] = 4
    assert client.post(f"/api/integration-review/{first['id']}/accept", json={'transaction_date': DAY}).status_code == 200
    state['actor'] = 1
    assert send(client)['register_close_receipt']['owner_review_recorded'] is False
    # Simulate the pre-change audit shape (username only). No current role lookup or repair.
    for event in db.query(AuditEvent).all():
        event.user_id = None
        event.after_json = '{}'
    db.get(User, 4).role = 'owner'
    db.commit()
    proof = send(client)['register_close_receipt']
    assert proof['owner_review_recorded'] is proof['currency_at_intake'] is proof['source_event_id'] is None
    assert db.query(AuditEvent).count() == 2


def test_review_conflicts_and_currency_drift(ctx):
    db, state, client = ctx
    original = send(client)
    for change in (dict(financial_account_id=43), dict(reconciliation_date='2026-10-09'),
                   dict(actual_counted=22, lines=[dict(amount=22)]), dict(notes='Changed')):
        assert client.post(ROUTE, json={**WIRE, **change}).status_code == 400
    assert send(client)['id'] == original['id']
    db.get(FinancialAccount, 42).currency = 'USD'
    db.commit()
    assert client.post(ROUTE, json=WIRE).status_code == 400
    state['actor'] = 2
    assert client.post(f"/api/integration-review/{original['id']}/accept", json={'transaction_date': DAY}).status_code == 400
    assert db.query(IntegrationReviewItem).one().status == 'ready_for_review'


def test_zero_is_explicit_and_partial_evidence_is_held(ctx):
    db, state, client = ctx
    for change in [dict(actual_counted=None), dict(actual_counted=False), dict(lines=[]), dict(currency='USD'),
                   dict(actual_counted=-25.5), dict(actual_counted=25.501), dict(financial_account_id=True),
                   dict(reconciliation_date='2026-02-30'), dict(status='closed'), dict(lines=[dict(amount=24)])]:
        assert client.post(ROUTE, json={**WIRE, **change}).status_code == 400
    assert db.query(IntegrationReviewItem).count() == 0
    wire = deepcopy(WIRE)
    wire['actual_counted'] = wire['lines'][0]['amount'] = 0
    response = client.post(ROUTE, json=wire)
    assert response.status_code == 200 and response.json()['amount'] == 0
    state['actor'] = 2
    assert client.post('/api/integration-review/intake', json=response.json()).status_code == 400


def test_legacy_direct_count_never_uses_a_label_as_source_identity(ctx):
    db, state, client = ctx
    db.add(CashReconciliation(financial_account_id=42, reconciliation_date=DAY, shift_name=WIRE['shift_name'],
                              counted_by='Dedicated POS', actual_counted=25.5, status='counted'))
    db.commit()
    path = '/api/reconciliations/?account_id=42'
    proof = client.get(path).json()[0]['register_close_receipt']
    assert proof['count_state'] == 'counted' and proof['account_currency_now'] == 'PHP'
    assert proof['source_event_id'] is proof['currency_at_intake'] is proof['recorded_posting_date'] is None
    assert proof['owner_review_recorded'] is None
    state['actor'] = 2
    assert 'register_close_receipt' not in client.get(path).json()[0]


def test_no_proof_from_changed_links_or_ambiguous_actor(ctx):
    db, state, client = ctx
    original = send(client)
    row = db.get(IntegrationReviewItem, original['id'])
    row.proposed_links_json = json.dumps({**original['proposed_links'], 'target_id': 'changed'})
    db.commit()
    assert client.post(ROUTE, json=WIRE).status_code == 400
    state['actor'] = 2
    path = f"/api/integration-review/{row.id}/accept"
    assert client.post(path, json={'transaction_date': DAY}).status_code == 400
    row.proposed_links_json = json.dumps(original['proposed_links'])
    db.commit()
    assert client.post(path, json={'transaction_date': DAY}).status_code == 200
    state['actor'] = 1
    db.add(AuditEvent(entity_type='integration_review_item', entity_id=row.id, action='accepted',
                      source_app='pos', correlation_id=row.correlation_id))
    db.commit()
    assert send(client)['register_close_receipt']['owner_review_recorded'] is None


V2 = ROUTE + '/v2'
IDENTITY = dict(version=2, event_uuid='3084d25f-1742-482a-804c-bb811bc43015', closer_staff_id=701)
STRICT = dict(WIRE, currency='PHP', close_identity=IDENTITY)


def import_closer(db, code='FX1', staff_id='701'):
    from app.models.entities import ExternalEmployeeReference
    ref = ExternalEmployeeReference(external_source='hidden_oasis_staff_payroll', employee_code=code,
                                    source_staff_id=staff_id, active=True)
    db.add(ref)
    db.commit()
    return ref


def test_strict_pending_only(ctx, monkeypatch):
    from app.services.integration_review_service import _serialize
    db, state, client = ctx
    closer = import_closer(db)
    assert client.post(V2, json=STRICT).status_code == 400
    monkeypatch.setenv('ACCOUNTING_POS_REGISTER_CLOSE_V2_ENABLED', 'true')
    assert client.post(ROUTE, json=STRICT).status_code == 400
    assert client.post(V2, json=WIRE).status_code == 400
    state['actor'] = 3
    assert client.post(V2, json=STRICT).status_code == 403
    state['actor'] = 1
    original = client.post(V2, json=STRICT).json()
    assert client.post(V2, json=STRICT).json() == original
    proof = original['register_close_receipt']
    assert proof['pos_event_uuid'] == IDENTITY['event_uuid'] and proof['closer_staff_id'] == 701
    assert proof['independent_review'] == 'unavailable' and proof['reviewer_staff_id'] is None
    assert proof['owner_review_recorded'] is None and proof['cash_posting'] == 'unverified'
    assert 'close_identity' not in _serialize(db.query(IntegrationReviewItem).one())['payload']
    import_closer(db, 'FX2', '702')
    for altered in [WIRE, dict(STRICT, shift_name='another-shift'),
                    dict(STRICT, close_identity=dict(IDENTITY, closer_staff_id=702)),
                    dict(STRICT, close_identity=dict(IDENTITY, event_uuid='6084d25f-1742-482a-804c-bb811bc43015'))]:
        assert client.post(ROUTE if altered is WIRE else V2, json=altered).status_code == 400
    closer.employee_code = 'NEW'
    db.commit()
    assert client.post(V2, json=STRICT).status_code == 400
    closer.employee_code = 'FX1'
    db.commit()
    state['actor'] = 2
    accept = f"/api/integration-review/{original['id']}/accept"
    response = client.post(accept, json={'transaction_date': DAY})
    assert response.status_code == 400 and 'Staff link unavailable' in response.text
    monkeypatch.delenv('ACCOUNTING_POS_REGISTER_CLOSE_V2_ENABLED')
    for action in ('reject', 'retry'):
        response = client.post(accept.replace('accept', action), json={'transaction_date': DAY, 'reason': 'fixture'})
        assert response.status_code == 400 and 'Staff link unavailable' in response.text
    assert db.query(IntegrationReviewItem).one().status == 'ready_for_review'
    assert db.query(AuditEvent).filter_by(action='accepted').count() == 0
    assert db.query(MoneyTransaction).count() == db.query(JournalEntry).count() == db.query(CashReconciliation).count() == 0


def test_strict_reject_unproven_evidence(ctx, monkeypatch):
    db, state, client = ctx
    monkeypatch.setenv('ACCOUNTING_POS_REGISTER_CLOSE_V2_ENABLED', 'true')
    assert client.post(V2, json=STRICT).status_code == 400
    ref = import_closer(db)
    for change in [dict(version=3), dict(version=2.0), dict(event_uuid=''), dict(closer_staff_id=None),
                   dict(closer_staff_id=True), dict(closer_staff_id='701'), dict(reviewer_staff_id=702)]:
        assert client.post(V2, json=dict(STRICT, close_identity=dict(IDENTITY, **change))).status_code == 400
    ref.active = False
    db.commit()
    assert client.post(V2, json=STRICT).status_code == 400
    import_closer(db, 'FX3')
    assert client.post(V2, json=STRICT).status_code == 400
    assert db.query(IntegrationReviewItem).count() == 0


def test_independence_contract_only():
    from app.services.pos_register_receipt import require_independent_staff
    require_independent_staff(701, 702)
    for staff in [701, None, True, '702', 0]:
        with pytest.raises(ValueError):
            require_independent_staff(701, staff)


def test_strict_owner_independent_acceptance(ctx, monkeypatch):
    db, state, client = ctx
    monkeypatch.setenv('ACCOUNTING_POS_REGISTER_CLOSE_V2_ENABLED', 'true')
    closer = import_closer(db)
    other = import_closer(db, 'FX2', '702')
    first = client.post(V2, json=STRICT)
    assert first.status_code == 200, first.text
    original = first.json()
    accept = f"/api/integration-review/{original['id']}/accept"
    state['actor'] = 2
    monkeypatch.setenv('ACCOUNTING_POS_REGISTER_CLOSE_REVIEW_ENABLED', 'true')
    mapping = dict(user_id=2, username='fixture-2', staff_id=702, reference_id=other.id,
                   employee_code='FX2', drawer_ids=[42])
    def config(value):
        monkeypatch.setenv('ACCOUNTING_POS_REGISTER_CLOSE_REVIEWERS_JSON', json.dumps(value))
    for wrong in ([], [dict(mapping, username='fixture-3')], [dict(mapping, drawer_ids=[43])],
                  [dict(mapping, reference_id=999)], [dict(mapping, employee_code='wrong')],
                  [dict(mapping, staff_id=701, reference_id=closer.id, employee_code='FX1')],
                  [mapping, mapping]):
        config(wrong)
        assert client.post(accept, json={'transaction_date': DAY}).status_code == 400
    config([mapping])
    other.active = False
    db.commit()
    assert client.post(accept, json={'transaction_date': DAY}).status_code == 400
    other.active = True
    db.commit()
    for payload in ({'transaction_date': '2026-10-09'}, {'transaction_date': DAY, 'account_id': 43},
                    {'transaction_date': DAY, 'actual_amount_paid': 25.5}):
        assert client.post(accept, json=payload).status_code == 400
    # A same-app admin isn't the scoped owner and cannot accept.
    state['actor'] = 4
    assert client.post(accept, json={'transaction_date': DAY}).status_code == 400
    state['actor'] = 2
    intake = db.query(AuditEvent).filter_by(action='intake_validated').one()
    saved = intake.after_json
    intake.after_json = '{}'
    db.commit()
    assert client.post(accept, json={'transaction_date': DAY}).status_code == 400
    intake.after_json = saved
    db.commit()
    response = client.post(accept, json={'transaction_date': DAY})
    assert response.status_code == 200, response.text
    assert 'close_identity' not in response.json()['payload']
    assert client.post(accept, json={'transaction_date': DAY}).status_code == 400
    state['actor'] = 1
    reviewed = client.post(V2, json=STRICT)
    assert reviewed.status_code == 200, reviewed.text
    proof = reviewed.json()['register_close_receipt']
    assert proof['independent_review'] == 'verified' and proof['reviewer_staff_id'] == 702
    assert proof['owner_review_recorded'] is True and proof['cash_posting'] == 'unverified'
    # Historical review witness remains immutable when the reviewer retires.
    other.active = False
    db.get(User, 2).role = 'staff'
    db.commit()
    config([])
    assert client.post(V2, json=STRICT).json() == reviewed.json()
    assert db.query(AuditEvent).filter_by(action='accepted').count() == 1
    assert all(db.query(model).count() == 0 for model in (MoneyTransaction, CashReconciliation, JournalEntry))
    # A damaged audit cannot manufacture verified acknowledgement.
    audit = db.query(AuditEvent).filter_by(action='accepted').one()
    audit.after_json = '{}'
    db.commit()
    assert client.post(V2, json=STRICT).json()['register_close_receipt']['independent_review'] == 'unavailable'
