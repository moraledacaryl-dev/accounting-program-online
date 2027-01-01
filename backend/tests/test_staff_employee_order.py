"""Fictional Staff #409 employee.sync envelopes through the authenticated HTTP route."""
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.integrations_payroll import router
from app.core.settings import settings
from app.db.database import Base, get_db
from app.models.entities import ExternalEmployeeReference as Ref, IntegrationReceipt

URL = '/api/integrations/payroll/employees'


def employee(i, active):
    return dict(employee_code=f'FIX-{i}', display_name=f'Fixture {i}', department='Kitchen',
                position='Cook', role='Regular', active=active, primary_department='Kitchen', source_staff_id=i)


def event(second, *rows, bulk=False):
    staff_id = None if bulk else rows[0]['source_staff_id']
    stamp = f'2030-01-01T10:00:{second:02}'
    return dict(external_source='hidden_oasis_staff_payroll', event_type='employee.sync',
                external_id=f'employee-sync:{staff_id or "all"}:{stamp}', generated_at=stamp,
                source_record_id=staff_id, source_record_type='Employees' if bulk else 'Employee',
                schema_version='2026-06-v1', payload={'employees': list(rows)})


@pytest.fixture
def receiver(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'fixture.sqlite'}", connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine, tables=[Ref.__table__, IntegrationReceipt.__table__])
    app = FastAPI()
    app.include_router(router, prefix='/api/integrations/payroll')

    def session():
        with Session(engine, autoflush=False) as db:
            yield db

    app.dependency_overrides[get_db] = session
    key = secrets.token_hex(32)
    monkeypatch.setattr(settings, 'integration_api_key', key)
    with TestClient(app) as client, Session(engine) as db:
        def send(body):
            return client.post(URL, json=body, headers={'X-Integration-Api-Key': key})
        yield client, send, db
    engine.dispose()


def test_newer_resignation_then_authorized_source_reactivation(receiver):
    client, send, db = receiver
    inactive = event(2, employee(1, False))
    assert client.post(URL, json=inactive).status_code == 401
    original = send(inactive).json()
    assert original['status'] == 'accepted'
    assert send(dict(event(1, employee(1, True)), generated_at='2031-03-01T00:00:00')).status_code == 409
    assert send(event(2, employee(1, True))).status_code == 409
    assert send(event(2, dict(employee(1, False), role='Owner'))).status_code == 409
    assert db.query(Ref).one().active is False
    assert send(event(3, employee(1, True))).status_code == 200
    retry = send(dict(inactive, generated_at='2031-03-01T00:00:00')).json()
    assert retry == dict(status='already_applied', receipt_id=original['receipt_id'])
    assert db.query(Ref).one().active is True
    assert db.query(IntegrationReceipt).count() == 2


def test_batch_max_never_orders_individuals_and_conflicts_are_atomic(receiver):
    _, send, db = receiver
    assert send(event(5, employee(1, False))).status_code == 200
    assert send(event(2, employee(2, True))).status_code == 200
    assert send(event(9, employee(3, True), employee(1, True), bulk=True)).status_code == 409
    assert db.query(Ref).count() == 2
    same = event(9, employee(2, True), employee(1, False), bulk=True)
    assert send(same).json()['outcome']['employee_references_upserted'] == 0
    assert send(event(3, employee(2, False))).status_code == 200
    assert send(event(4, employee(1, True))).status_code == 409
    assert send(same).json()['status'] == 'already_applied'
    assert send(event(10, employee(2, True), employee(2, False), bulk=True)).status_code == 409
    assert not any(row.active for row in db.query(Ref))


def test_unversioned_and_malformed_evidence(receiver):
    _, send, db = receiver
    legacy = dict(event(1, employee(1, False)), external_id='legacy')
    assert send(legacy).status_code == 200
    assert send(event(3, employee(1, True))).status_code == 409
    assert send(event(3, employee(2, False))).status_code == 200
    new = event(4, employee(2, True))
    for key in (None, '', 'employee-sync:2:invalid', 'employee-sync:2:2030-02-30T00:00:00'):
        assert send(dict(new, external_id=key)).status_code == 422
    assert send(dict(new, external_id='another-legacy')).status_code == 409
    assert send(dict(new, source_record_id=1)).status_code == 409
    assert send(event(5, dict(employee(2, False), employee_code='FIX-1'))).status_code == 409
    assert send(event(5, employee(2, 'false'))).status_code == 422
    assert db.query(IntegrationReceipt).count() == 2
    assert not any(row.active for row in db.query(Ref))


def test_concurrent_first_delivery_and_retry(receiver):
    _, send, db = receiver
    gate = Barrier(3)

    def deliver(body):
        gate.wait(timeout=5)
        return send(body)

    latest = event(2, employee(1, False))
    with ThreadPoolExecutor(max_workers=3) as pool:
        older, first, second = pool.map(deliver, [event(1, employee(1, True)), latest, latest])
    assert older.status_code in (200, 409)
    assert {r.json()['status'] for r in (first, second)} == {'accepted', 'already_applied'}
    assert first.json()['receipt_id'] == second.json()['receipt_id']
    assert db.query(Ref).one().active is False


def test_bulk_bootstrap_and_unproven_reference_do_not_acquire_guessed_versions(receiver):
    _, send, db = receiver
    initial = event(7, employee(1, False), employee(2, True), bulk=True)
    assert send(initial).status_code == 200
    assert send(event(8, employee(1, True))).status_code == 409
    assert send(event(9, employee(1, True), bulk=True)).status_code == 409
    assert db.query(Ref).filter_by(source_staff_id='1').one().active is False
    assert db.query(IntegrationReceipt).count() == 1


def revised(*rows, bulk=False):
    import hashlib
    envelope = event(1, *rows, bulk=bulk)
    vector = ','.join(f"{r['source_staff_id']}:{r['source_revision']}" for r in rows)
    key = 'all:' + hashlib.sha256(vector.encode('ascii')).hexdigest() if bulk else vector
    envelope['external_id'] = 'employee-sync:r1:' + key
    return envelope


def test_revision_order_across_single_and_bulk_same_second(receiver):
    client, send, db = receiver
    first = dict(employee(1, True), source_revision=1)
    resigned = dict(employee(1, False), source_revision=2)
    other = dict(employee(2, True), source_revision=17)
    assert client.post(URL, json=revised(first)).status_code == 401
    assert send(revised(first)).status_code == 200
    batch = revised(resigned, other, bulk=True)
    assert send(batch).status_code == 200
    assert send(revised(resigned)).json()['outcome']['employee_references_upserted'] == 0
    assert send(revised(dict(resigned, active=True), bulk=True)).status_code == 409
    assert send(revised(dict(other, source_revision=16))).status_code == 409
    assert send(revised(dict(first, source_revision=3), dict(other, source_revision=16), bulk=True)).status_code == 409
    assert db.query(Ref).filter_by(source_staff_id='1').one().active is False
    assert send(revised(dict(first, source_revision=3))).status_code == 200
    assert send(batch).json()['status'] == 'already_applied'
    assert send(revised(resigned, bulk=True)).status_code == 409
    db.expire_all()
    assert db.query(Ref).filter_by(source_staff_id='1').one().active is True
    assert db.query(IntegrationReceipt).count() == 4


def test_no_downgrade_or_implicit_legacy_binding(receiver):
    _, send, db = receiver
    row = dict(employee(1, True), source_revision=1)
    assert send(event(1, employee(1, True))).status_code == 200
    assert send(revised(row)).status_code == 409
    assert send(revised(dict(employee(2, False), source_revision=1))).status_code == 200
    assert send(event(9, employee(2, True))).status_code == 409
    assert send(event(9, row)).status_code == 422
    assert send(revised(row, dict(row, employee_code='OTHER'), bulk=True)).status_code == 409
    assert db.query(Ref).filter_by(source_staff_id='1').one().source_revision is None


@pytest.mark.parametrize('value', [None, False, 0, -1, '1', 2**63])
def test_partial_revision_evidence_is_atomic(receiver, value):
    _, send, db = receiver
    batch = revised(dict(employee(1, True), source_revision=1),
                    dict(employee(2, False), source_revision=2), bulk=True)
    batch['payload']['employees'][1]['source_revision'] = value
    assert send(batch).status_code == 422
    del batch['payload']['employees'][1]['source_revision']
    assert send(batch).status_code == 422
    assert db.query(Ref).count() == db.query(IntegrationReceipt).count() == 0


@pytest.fixture
def comparison(receiver, monkeypatch):
    from app.models.auth_security import RevokedAccessToken
    from app.models.entities import User
    from app.services.auth_service import create_access_token

    client, send, db = receiver
    Base.metadata.create_all(db.get_bind(), tables=[User.__table__, RevokedAccessToken.__table__])
    monkeypatch.setattr(settings, 'staff_baseline_preflight', True)
    monkeypatch.setattr(settings, 'secret_key', secrets.token_hex(32))
    for role in ('owner', 'admin'):
        db.add(User(username=role, role=role, hashed_password='unused'))
    db.commit()
    assert send(event(1, employee(21, True))).status_code == 200
    # Exact Staff BaselineTests.test_snapshot_only owner response.
    probe = dict(source_staff_id=21, reference_id=1, receipt_id=1, source_revision=1, active=True,
                 digest='2155d762383f368371023bac63eb8dbe7b204a2a7c11581fae63fc969adf4244')

    def review(role='owner', **changes):
        headers = {'Authorization': 'Bearer ' + create_access_token(role)} if role else {}
        return client.post('/api/integrations/payroll/employee-baseline/preflight',
                           headers=headers, json=dict(probe, **changes))
    return review, send, db


def test_comparison_is_not_a_grant_or_a_replay(comparison):
    review, send, db = comparison
    for _ in range(2):
        result = review()
        assert result.json() == {'comparison': 'fields_match', 'freshness': 'unverified', 'binding': 'held'}
        assert result.headers['cache-control'] == 'no-store'
    assert send(revised(dict(employee(21, False), source_revision=2))).status_code == 409
    assert db.query(IntegrationReceipt).count() == 1
    ref = db.query(Ref).one()
    assert ref.source_revision is None and ref.active and ref.role == 'Regular'


def test_comparison_strict_owner_and_exact_evidence(comparison, monkeypatch):
    review, send, db = comparison
    assert review(None).status_code == 401
    assert review('admin').status_code == 403
    for mismatch in (dict(active=False), dict(source_revision=2), dict(reference_id=2),
                     dict(receipt_id=2), dict(digest='0' * 64), dict(source_staff_id=22)):
        assert review(**mismatch).status_code == 409
    assert review(source_revision=True).status_code == 422
    assert send(event(2, employee(21, False))).status_code == 200
    assert review().status_code == 409
    monkeypatch.setattr(settings, 'staff_baseline_preflight', False)
    assert review().status_code == 404


def test_ambiguous_legacy_identity_is_held(comparison):
    review, _, db = comparison
    ref = db.query(Ref).one()
    db.add(Ref(external_source=ref.external_source, source_staff_id='21', employee_code='OTHER'))
    db.commit()
    assert review().status_code == 409
