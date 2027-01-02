"""Fictional custody checks through the reconciliation HTTP routes."""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user
from app.api.reconciliations import router
from app.db.database import Base, get_db
from app.models.entities import CashReconciliation, FinancialAccount, PeriodLock, User

URL = '/api/reconciliations/'
COUNT = dict(financial_account_id=101, reconciliation_date='2032-01-10',
             actual_counted=100, counted_by='Someone Else', shift_name='Fixture')


def test_independent_reconciliation():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(FinancialAccount(id=101, name='Fixture drawer', code='FICT-535',
                                account_type='cash_drawer', currency='PHP', requires_physical_count=True,
                                is_active=True, opening_balance=100, current_balance=100))
        for i, name in enumerate(['counter', 'reviewer', 'closer'], 1):
            db.add(User(id=i, username=name, role='owner', is_active=True, hashed_password='fixture'))
        db.commit()
        actor = SimpleNamespace(id=1)
        app = FastAPI()
        app.include_router(router, prefix=URL.rstrip('/'))
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: db.get(User, actor.id)
        with TestClient(app) as client:
            for status in [' Reviewed ', 'closed', 'reversed']:
                assert client.post(URL, json=dict(COUNT, status=status)).status_code == 400
                assert db.query(CashReconciliation).count() == 0
            result = client.post(URL, json=COUNT)
            assert result.status_code == 200, result.text
            key = result.json()['id']
            path = URL + str(key)

            def saved():
                db.expire_all()
                return db.get(CashReconciliation, key)

            assert saved().counted_by == 'counter'
            for status in ['reviewed', 'closed', 'reversed']:
                assert client.put(path, json=dict(COUNT, status=status)).status_code == 400
                assert saved().status == 'counted'
            review = {'action_date': '2032-02-10'}
            close = {'action_date': '2032-03-10'}
            for action in ['/approve', '/close']:
                assert client.post(path + action, json=review).status_code == 400
                assert saved().approved_by is None
            actor.id = 2
            assert client.post(path + '/approve', json=review).status_code == 200
            lock = PeriodLock(period_key='2032-02', scope='bir', is_locked=True)
            db.add(lock)
            db.commit()
            assert client.post(URL, json=COUNT).status_code == 400
            assert client.put(path, json=COUNT).status_code == 400
            assert client.post(path + '/close', json=close).status_code == 400
            assert saved().approved_by == 'reviewer'
            lock.is_locked = False
            db.commit()
            assert client.put(path, json=COUNT).status_code == 200
            assert saved().counted_by == 'reviewer'
            assert saved().approved_by is None and saved().posted_at is None
            assert client.post(path + '/approve', json=review).status_code == 400
            actor.id = 1
            assert client.post(URL, json=dict(COUNT, denomination_counts={'bill_100': 1})).status_code == 200
            assert saved().counted_by == 'counter'
            actor.id = 2
            assert client.post(path + '/approve', json=review).status_code == 200
            actor.id = 3
            assert client.post(path + '/close', json=close).status_code == 200
            assert client.post(path + '/close', json=review).status_code == 400
            assert saved().approved_by == 'reviewer'
            assert saved().closed_at == close['action_date']
            assert len(saved().lines) == 1
