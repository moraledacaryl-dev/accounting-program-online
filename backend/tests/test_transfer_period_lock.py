"""Fictional transfer routes preserve both endpoints' locked-period history."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.transfers import router
from app.api.deps import get_current_user
from app.db.database import Base, get_db
from app.models.entities import AccountTransfer, FinancialAccount, PeriodLock, User

URL = '/api/transfers'
OLD = '2026-11-15'
OPEN = '2026-12-15'


@pytest.fixture
def ctx():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            User(id=1, username='fictional-owner', role='owner', is_active=True, hashed_password='fixture'),
            FinancialAccount(id=101, code='FICT-SOURCE', name='Fictional source', currency='PHP',
                             account_type='cash_drawer', current_balance=100, opening_balance=100, is_active=True),
            FinancialAccount(id=102, code='FICT-DEST', name='Fictional destination', currency='PHP',
                             account_type='cash_drawer', current_balance=0, opening_balance=0, is_active=True),
        ])
        db.commit()
        app = FastAPI()
        app.include_router(router, prefix=URL)
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: db.get(User, 1)
        with TestClient(app) as client:
            yield db, client
    engine.dispose()


def create(ctx, *, day=OLD, status='posted'):
    response = ctx[1].post(URL+'/', json={'transfer_date': day, 'from_account_id': 101, 'to_account_id': 102,
                                       'amount': 25, 'status': status, 'auto_post_accounting': False,
                                       'reference_no': 'FICT-ORIGINAL'})
    assert response.status_code == 200, response.text
    return response.json()['id']


def lock(ctx, day):
    ctx[0].add(PeriodLock(scope='bir', period_key=day[:7], is_locked=True, locked_by='fictional-owner'))
    ctx[0].commit()


def snapshot(db, ident):
    db.expire_all()
    row = db.get(AccountTransfer, ident)
    return (row.transfer_date, row.posted_at, row.status, row.amount, row.notes, row.approved_by,
            row.from_account_id, row.to_account_id,
            db.get(FinancialAccount, 101).current_balance, db.get(FinancialAccount, 102).current_balance,
            db.query(AccountTransfer).count())


@pytest.mark.parametrize('action,status', [('edit', 'posted'), ('cancel', 'posted'),
                                           ('approve', 'pending_approval'), ('delete', 'draft'),
                                           ('reverse', 'pending_approval')])
def test_locked_original_period_holds_noncompensating_mutations(ctx, action, status):
    db, client = ctx
    ident = create(ctx, status=status)
    original = snapshot(db, ident)
    lock(ctx, OLD)
    path = f'{URL}/{ident}'
    if action == 'edit':
        response = client.put(path, json={'transfer_date': OPEN, 'amount': 30})
    elif action == 'delete':
        response = client.delete(path)
    else:
        response = client.post(f'{path}/{action}', json={'action_date': OPEN, 'reason': 'Fictional test'})
    assert response.status_code == 400, response.text
    assert 'locked' in response.json()['detail']
    assert snapshot(db, ident) == original


def test_destination_and_approval_day_are_locked(ctx):
    db, client = ctx
    ident = create(ctx, day=OPEN, status='pending_approval')
    original = snapshot(db, ident)
    lock(ctx, OLD)
    path = f'{URL}/{ident}'
    for operation in (lambda: client.put(path, json={'transfer_date': OLD}),
                      lambda: client.post(path+'/approve', json={'action_date': OLD})):
        response = operation()
        assert response.status_code == 400, response.text
        assert snapshot(db, ident) == original


def test_historical_approval_date_is_not_erased(ctx):
    db, client = ctx
    ident = create(ctx, day=OPEN, status='pending_approval')
    path = f'{URL}/{ident}'
    assert client.post(path+'/approve', json={'action_date': OLD}).status_code == 200
    original = snapshot(db, ident)
    lock(ctx, OLD)
    for operation in (lambda: client.put(path, json={'amount': 35}),
                      lambda: client.post(path+'/cancel', json={'action_date': OPEN}),
                      lambda: client.post(path+'/approve', json={'action_date': OPEN})):
        response = operation()
        assert response.status_code == 400, response.text
        assert snapshot(db, ident) == original


def test_locked_original_can_only_be_compensated_on_open_date(ctx):
    db, client = ctx
    ident = create(ctx)
    lock(ctx, OLD)
    path = f'{URL}/{ident}/reverse'
    assert client.post(path, json={'action_date': OLD, 'reason': 'Fictional correction'}).status_code == 400
    response = client.post(path, json={'action_date': OPEN, 'reason': 'Fictional correction'})
    assert response.status_code == 200, response.text
    original = response.json()['original']
    reversal = response.json()['reversal']
    assert original['status'] == 'reversed' and original['transfer_date'] == OLD
    assert reversal['reversed_from_id'] == ident and reversal['transfer_date'] == OPEN
    assert (reversal['from_account_id'], reversal['to_account_id'], reversal['amount']) == (102, 101, 25)
    assert snapshot(db, ident)[-3:] == (100, 0, 2)


def test_unlocked_transfer_mutations_still_work(ctx):
    db, client = ctx
    ident = create(ctx, day=OPEN, status='draft')
    path = f'{URL}/{ident}'
    assert client.put(path, json={'amount': 30, 'status': 'pending_approval'}).status_code == 200
    assert client.post(path+'/approve', json={'action_date': OPEN}).status_code == 200
    assert snapshot(db, ident)[-3:] == (70, 30, 1)
    assert client.post(path+'/cancel', json={'action_date': OPEN}).status_code == 200
    assert snapshot(db, ident)[-3:] == (100, 0, 1)
    assert client.delete(path).status_code == 200
    assert db.query(AccountTransfer).count() == 0
