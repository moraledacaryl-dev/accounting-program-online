"""Retirement of one unused internal safe must never delete financial history."""
from types import SimpleNamespace
from datetime import date
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import deps, financial_accounts
from app.db.database import Base, get_db
from app.models.entities import (
    AccountTransfer, AuditEvent, CashReconciliation, CashflowTemplate, EventBooking,
    EventPayment, FinancialAccount, IntegrationReviewItem, MoneyTransaction, User,
)
from app.models.reception_payment import ReceptionPaymentObservation, ReceptionPaymentDecision
from app.models.cash_custody import CashCustodyObservation
from app.schemas.cashflow import AccountTransferCreate, CashReconciliationCreate, CashflowTemplateCreate, MoneyTransactionCreate
from app.services.cashflow_service import (
    cashflow_summary, create_cash_reconciliation, create_money_transaction, create_template,
    create_transfer, ensure_default_financial_accounts,
)


@pytest.fixture
def ctx(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        safe = FinancialAccount(name='Fictional Main Safe', code='SAFE-MAIN', account_type='safe',
                                currency='PHP', is_active=True, opening_balance=0, current_balance=0,
                                requires_daily_reconciliation=True, requires_physical_count=True)
        other = FinancialAccount(name='Fictional other drawer', code='TEST-DRAWER', account_type='cash_drawer',
                                 currency='PHP', is_active=True, opening_balance=20, current_balance=20)
        db.add_all([safe, other]); db.commit()
        actor = SimpleNamespace(id=999, username='fictional-owner', role='owner', permissions=set())
        for key in ('ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID', 'ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE',
                    'ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON', 'ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON',
                    'ACCOUNTING_RECEPTION_PAYMENT_REPORTED_DESTINATIONS_JSON', 'ACCOUNTING_CASH_CUSTODY_SCOPE_JSON',
                    'ACCOUNTING_CASH_CUSTODY_ENABLED'):
            monkeypatch.delenv(key, raising=False)
        app = FastAPI()
        app.include_router(financial_accounts.router, prefix='/financial-accounts')
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[deps.get_current_user] = lambda: actor
        monkeypatch.setattr(deps, 'get_user_permission_keys', lambda _db, user: user.permissions)
        with TestClient(app) as client:
            yield db, safe.id, other.id, actor, client
    engine.dispose()


def retire(client, account_id, **extra):
    return client.put(f'/financial-accounts/{account_id}', json={'is_active': False, **extra})


def test_owner_can_retire_unused_main_safe_without_erasing_identity_and_restore(ctx):
    db, safe_id, other_id, actor, client = ctx
    result = retire(client, safe_id)
    assert result.status_code == 200, result.text
    assert result.json()['is_active'] is False
    assert db.get(FinancialAccount, safe_id).current_balance == 0
    assert db.get(FinancialAccount, other_id).is_active is True
    ensure_default_financial_accounts(db)
    assert db.query(FinancialAccount).filter_by(code='SAFE-MAIN').count() == 1
    assert safe_id not in {row['id'] for row in client.get('/financial-accounts/?only_active=true').json()}
    assert safe_id in {row['id'] for row in client.get('/financial-accounts/').json()}
    assert safe_id not in {row['id'] for row in cashflow_summary(db)['accounts_requiring_reconciliation']}
    assert db.query(MoneyTransaction).count() == db.query(AccountTransfer).count() == 0
    audit = db.query(AuditEvent).filter_by(entity_type='financial_account', entity_id=safe_id).one()
    assert (audit.action, audit.username) == ('retire', actor.username)
    result = client.put(f'/financial-accounts/{safe_id}', json={'is_active': True})
    assert result.status_code == 200, result.text
    assert result.json()['is_active'] is True
    assert db.query(AuditEvent).filter_by(entity_type='financial_account', entity_id=safe_id).count() == 2


@pytest.mark.parametrize('field', ['opening_balance', 'current_balance'])
def test_no_retirement_with_nonzero_balance(ctx, field):
    db, safe_id, _, _, client = ctx
    setattr(db.get(FinancialAccount, safe_id), field, 0.0001); db.commit()
    result = retire(client, safe_id)
    assert result.status_code == 400
    assert db.get(FinancialAccount, safe_id).is_active is True


def test_retirement_requires_exact_owner_and_no_simultaneous_balance_changes(ctx):
    db, safe_id, _, actor, client = ctx
    actor.role = 'manager'; actor.permissions = {'cashflow.transfers'}
    assert retire(client, safe_id).status_code == 403
    actor.role = 'owner'
    assert retire(client, safe_id, current_balance=0).status_code == 400
    assert db.get(FinancialAccount, safe_id).is_active is True


@pytest.mark.parametrize('ref_kind', ['money', 'transfer_in', 'transfer_out', 'count', 'template', 'event', 'review'])
def test_retirement_fails_on_any_reference_even_if_balance_zero(ctx, ref_kind):
    db, safe_id, other_id, _, client = ctx
    if ref_kind == 'money':
        row = MoneyTransaction(financial_account_id=safe_id, direction='in', amount=1, status='draft')
    elif ref_kind in {'transfer_in', 'transfer_out'}:
        source, target = (other_id, safe_id) if ref_kind == 'transfer_in' else (safe_id, other_id)
        row = AccountTransfer(from_account_id=source, to_account_id=target, amount=1, status='draft')
    elif ref_kind == 'count':
        row = CashReconciliation(financial_account_id=safe_id, reconciliation_date='2026-12-28', status='counted')
    elif ref_kind == 'template':
        row = CashflowTemplate(name='Fictional template', default_account_id=safe_id, is_active=True)
    elif ref_kind == 'event':
        event = EventBooking(event_no='TEST-EVENT'); db.add(event); db.flush()
        row = EventPayment(event_booking_id=event.id, financial_account_id=safe_id, amount=1)
    else:
        row = IntegrationReviewItem(source_app='test', source_event_id='fixture', source_entity_type='receipt',
                                    financial_effect='cash_in', proposed_account_id=safe_id, idempotency_key='fixture')
    db.add(row); db.commit()
    result = retire(client, safe_id)
    assert result.status_code == 400, result.text
    assert 'references' in result.json()['detail']
    assert db.get(FinancialAccount, safe_id).is_active is True
    assert db.get(type(row), row.id) is not None


def test_configured_receiving_or_daily_cash_account_is_not_retired(ctx, monkeypatch):
    db, safe_id, _, _, client = ctx
    monkeypatch.setenv('ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID', str(safe_id))
    assert retire(client, safe_id).status_code == 400
    monkeypatch.delenv('ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID')
    monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON', '{"accounts":{"vault":{"id":'+str(safe_id)+',"code":"SAFE-MAIN"}}}')
    assert retire(client, safe_id).status_code == 400
    assert db.get(FinancialAccount, safe_id).is_active is True


def test_retired_account_rejects_new_movements_counts_and_templates(ctx):
    db, safe_id, other_id, actor, client = ctx
    assert retire(client, safe_id).status_code == 200
    attempts = [
        lambda: create_money_transaction(db, MoneyTransactionCreate(direction='in', financial_account_id=safe_id, amount=1, status='draft')),
        lambda: create_transfer(db, AccountTransferCreate(from_account_id=other_id, to_account_id=safe_id, amount=1)),
        lambda: create_transfer(db, AccountTransferCreate(from_account_id=safe_id, to_account_id=other_id, amount=1, allow_overdraw=True)),
        lambda: create_cash_reconciliation(db, CashReconciliationCreate(financial_account_id=safe_id, reconciliation_date='2026-12-28', actual_counted=0), username=actor.username),
        lambda: create_template(db, CashflowTemplateCreate(name='Fictional invalid template', direction='in', default_account_id=safe_id)),
    ]
    for attempt in attempts:
        with pytest.raises(ValueError, match='inactive'):
            attempt()
        db.rollback()
    assert db.query(MoneyTransaction).count() == db.query(AccountTransfer).count() == 0
    assert db.query(CashReconciliation).count() == db.query(CashflowTemplate).count() == 0


def test_retirement_holds_configured_online_account_and_invalid_mapping(ctx,monkeypatch):
    db,safe_id,_,_,client=ctx
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON',json.dumps({str(safe_id):'SAFE-MAIN'}))
    assert retire(client,safe_id).status_code==400
    monkeypatch.delenv('ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON')
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_REPORTED_DESTINATIONS_JSON',json.dumps({'owner_gcash':{'id':safe_id,'code':'SAFE-MAIN'}}))
    assert retire(client,safe_id).status_code==400
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_REPORTED_DESTINATIONS_JSON','not json')
    assert retire(client,safe_id).status_code==400
    assert db.get(FinancialAccount,safe_id).is_active is True


@pytest.mark.parametrize('ref_kind',['claimed_id','claimed_code','verified_id','review_history'])
def test_retirement_holds_online_evidence_references_even_when_disabled(ctx,monkeypatch,ref_kind):
    db,safe_id,_,_,client=ctx
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED','false')
    db.add(User(id=77,username='fictional-staff',role='staff',hashed_password='fixture',is_active=True));db.flush()
    data=dict(actor_id=77,canonical_staff_id='101',actor_display_name='Fictional Staff',request_key='fictional-key',payload_hash='fixture',
        business_date=date(2026,12,28),method='gcash',amount=1,status='unconfirmed')
    if ref_kind=='claimed_id': data['reported_destination_account_id']=safe_id
    if ref_kind=='claimed_code': data['reported_destination_account_code']='SAFE-MAIN'
    if ref_kind=='verified_id': data['verified_receiving_account_id']=safe_id
    row=ReceptionPaymentObservation(**data);db.add(row);db.flush()
    if ref_kind=='review_history':
        db.add(ReceptionPaymentDecision(observation_id=row.id,revision=1,reviewer_id=77,action='flag',reason='Fictional historical evidence',receiving_account_id=safe_id))
    db.commit()
    result=retire(client,safe_id)
    assert result.status_code==400,result.text
    assert db.get(FinancialAccount,safe_id).is_active is True
    assert db.get(ReceptionPaymentObservation,row.id) is not None

@pytest.mark.parametrize('kind',['id','code','duplicate','malformed','invalid_type'])
def test_retirement_holds_configured_custody_even_when_capture_disabled(ctx,monkeypatch,kind):
    db,safe_id,other_id,_,client=ctx
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_ENABLED','false')
    mapping={'id':safe_id if kind=='id' else other_id,'code':' SAFE-MAIN ' if kind=='code' else 'TEST-DRAWER','type':'safe'}
    scope={'accounts':{'vault':mapping},'staff':{},'reviewers':{}}
    if kind=='invalid_type':mapping['type']='bank'
    raw=json.dumps(scope)
    if kind=='duplicate':raw='{"accounts":{},"accounts":{"vault":'+json.dumps(mapping)+'},"staff":{},"reviewers":{}}'
    if kind=='malformed':raw='not json'
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_SCOPE_JSON',raw)
    result=retire(client,safe_id)
    assert result.status_code==400,result.text
    assert 'custody' in result.json()['detail'].lower()
    assert db.get(FinancialAccount,safe_id).is_active is True

def test_unrelated_valid_custody_scope_does_not_block_unused_safe(ctx,monkeypatch):
    db,safe_id,other_id,_,client=ctx
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_SCOPE_JSON',json.dumps({'accounts':{'reception_drawer':{'id':other_id,'code':'TEST-DRAWER','type':'cash_drawer'}},'staff':{},'reviewers':{}}))
    result=retire(client,safe_id)
    assert result.status_code==200,result.text
    assert db.get(FinancialAccount,other_id).is_active is True

@pytest.mark.parametrize('state',['open','closed','reviewed','historical_code'])
def test_retirement_holds_persisted_custody_evidence_even_when_disabled_and_unmapped(ctx,monkeypatch,state):
    db,safe_id,other_id,_,client=ctx
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_ENABLED','false')
    db.add_all([User(id=77,username='fictional-custodian',role='staff',hashed_password='fixture',is_active=True),
        User(id=78,username='fictional-reviewer',role='owner',hashed_password='fixture',is_active=True)])
    db.flush()
    data=dict(account_id=other_id if state=='historical_code' else safe_id,account_key='vault',
        account_code='SAFE-MAIN',active_account_id=safe_id if state=='open' else None,
        actor_id=77,actor_username='fictional-custodian',staff_id='101',
        request_key='12345678-1234-1234-1234-123456789012',business_date='2026-12-28',
        opening_amount=0,opening_note='Fictional physical count',opened_at='2026-12-28T00:00:00+00:00')
    if state!='open':
        data.update(closing_amount=0,closing_note='Fictional closing count',closed_at='2026-12-28T03:00:00+00:00',closing_business_date='2026-12-28')
    if state=='reviewed':
        data.update(reviewer_id=78,reviewer_username='fictional-reviewer',reviewed_at='2026-12-28T05:00:00+00:00',review_decision='verified',review_reason='Independent evidence checked')
    row=CashCustodyObservation(**data);db.add(row);db.commit()
    result=retire(client,safe_id)
    assert result.status_code==400,result.text
    assert 'references' in result.json()['detail']
    assert db.get(FinancialAccount,safe_id).is_active is True
    assert db.get(CashCustodyObservation,row.id) is not None
    assert db.query(MoneyTransaction).count()==db.query(AccountTransfer).count()==0
