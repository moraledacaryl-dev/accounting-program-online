"""Fictional owner metadata review; no ledger or bootstrap mutation."""
import json
from datetime import datetime
import pytest
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.api import api_router,deps
from app.db.database import Base,get_db
from app.models.entities import User,FinancialAccount,AuditEvent,AccountTransfer,MoneyTransaction,CashReconciliation,JournalEntry
from app.services.account_setup import DRAFT_ACTION,REUSE_ACTION,LEGACY_ACTION
PATH='/api/account-setup'
@pytest.fixture
def ctx(monkeypatch):
    eng=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(eng)
    with Session(eng) as db:
        db.add_all([User(id=1,username='fictional-owner',role='owner',hashed_password='fixture',is_active=True,must_change_password=False),
            User(id=2,username='fictional-staff',role='staff',hashed_password='fixture',is_active=True,must_change_password=False),
            User(id=3,username='fictional-manager',role='manager',hashed_password='fixture',is_active=True,must_change_password=False),
            FinancialAccount(id=21,name='Fictional Cafe',code='DRW-CAFE-FICT',account_type='cash_drawer',currency='PHP',is_active=True,opening_balance=100,current_balance=120),
            FinancialAccount(id=22,name='Historical Pool Cafe',code='DRW-OLD-POOL-FICT',account_type='cash_drawer',currency='PHP',is_active=False,opening_balance=20,current_balance=10)])
        db.commit()
        state={'id':1};app=FastAPI();app.include_router(api_router,prefix='/api')
        app.dependency_overrides[get_db]=lambda:db
        app.dependency_overrides[deps.get_current_user]=lambda:db.get(User,state['id'])
        monkeypatch.setattr(deps,'get_user_permission_keys',lambda db,user:{'cashflow.transfers','cashflow.view'})
        with TestClient(app) as client:yield db,state,client
    eng.dispose()
def h(i):return {'X-Account-Setup-Operator':str(i)}
def draft(**changes):return {'key':'pool_money','name':'Fictional Pool Money','code':'DRW-POOL-MONEY-FICT','account_type':'cash_drawer','reason':'Checked separate fictional physical box','distinct_verified':True,**changes}
def test_draft_metadata_only_and_immutable(ctx):
    db,state,client=ctx
    before=client.get(PATH+'/review',headers=h(1));assert before.status_code==200,before.text
    assert len(before.json()['accounts'])==2
    assert 'opening_balance' not in before.text and 'current_balance' not in before.text
    result=client.post(PATH+'/draft',headers=h(1),json=draft());assert result.status_code==200,result.text
    body=result.json();assert body['active'] is False and body['physical_count'] is False and body['reconciliation']=='none'
    assert body['decision']=='Draft — opening not established'
    assert 'balance' not in result.text.lower()
    assert datetime.fromisoformat(body['reviewed_at']).utcoffset().total_seconds()==0
    row=db.get(FinancialAccount,body['id'])
    assert row.is_active is False and row.current_balance==0 and row.opening_balance==0
    assert db.query(FinancialAccount).count()==3
    assert db.get(FinancialAccount,21).current_balance==120
    assert db.get(FinancialAccount,22).current_balance==10
    assert all(db.query(model).count()==0 for model in (MoneyTransaction,AccountTransfer,CashReconciliation,JournalEntry))
    audit=db.query(AuditEvent).filter_by(entity_id=row.id,action=DRAFT_ACTION).one()
    assert audit.user_id==1 and audit.username=='fictional-owner'
    assert json.loads(audit.after_json)['opening_status']=='unestablished'
    # Even a permitted generic financial-account editor cannot activate or edit a draft.
    for payload in [{'is_active':True},{'opening_balance':100},{'notes':'Remove marker'},{'requires_physical_count':True}]:
        r=client.put('/api/financial-accounts/'+str(row.id),json=payload)
        assert r.status_code==409,r.text
    assert db.get(FinancialAccount,row.id).is_active is False
    assert client.post(PATH+'/draft',headers=h(1),json=draft()).status_code==409
    assert db.query(FinancialAccount).count()==3
def test_owner_only_and_stale_operator(ctx):
    db,state,client=ctx
    assert client.get(PATH+'/review',headers=h(2)).status_code==409
    for uid in (2,3):
        state['id']=uid
        assert client.get(PATH+'/review',headers=h(uid)).status_code==403
        assert client.post(PATH+'/draft',headers=h(uid),json=draft()).status_code==403
    state['id']=1
    db.get(User,1).must_change_password=True;db.commit()
    assert client.get(PATH+'/review',headers=h(1)).status_code==403
    assert db.query(FinancialAccount).count()==2
@pytest.mark.parametrize('changes,status',[({'name':'Fictional Café'},409),({'code':'drw-old-pool-fict'},409),({'name':'Historical Pool-Cafe'},409),
    ({'key':'owner_gcash'},422),({'account_type':'bank'},422),({'distinct_verified':False},422),
    ({'name':'Fictional wallet 123456789'},422),({'opening_balance':99},422),({'is_active':True},422)])
def test_duplicate_or_invalid_draft_fails_closed(ctx,changes,status):
    db,_,client=ctx
    result=client.post(PATH+'/draft',headers=h(1),json=draft(**changes));assert result.status_code==status,result.text
    assert db.query(FinancialAccount).count()==2 and db.query(AuditEvent).count()==0
def test_review_reuse_and_legacy_hold_do_not_change_financial_account(ctx):
    db,_,client=ctx
    p={'decision':'reuse','account_id':21,'key':'cafe_till','reason':'Confirmed separate fictional cafe till','verified':True}
    result=client.post(PATH+'/review-existing',headers=h(1),json=p);assert result.status_code==200,result.text
    assert result.json()['decision']=='Reuse reviewed'
    assert db.query(AuditEvent).filter_by(entity_id=21,action=REUSE_ACTION).count()==1
    assert client.post(PATH+'/review-existing',headers=h(1),json=p).status_code==409
    # Same logical identity cannot be newly drafted after a reviewed reuse.
    assert client.post(PATH+'/draft',headers=h(1),json=draft(key='cafe_till')).status_code==409
    legacy={'decision':'legacy_hold','account_id':22,'key':None,'reason':'Historical identity held for reconciliation','verified':True}
    result=client.post(PATH+'/review-existing',headers=h(1),json=legacy);assert result.status_code==200,result.text
    assert result.json()['decision']=='Legacy hold'
    assert db.query(AuditEvent).filter_by(entity_id=22,action=LEGACY_ACTION).count()==1
    assert db.get(FinancialAccount,21).current_balance==120 and db.get(FinancialAccount,21).is_active
    assert db.get(FinancialAccount,22).current_balance==10 and not db.get(FinancialAccount,22).is_active
    assert db.query(FinancialAccount).count()==2
    assert all(db.query(model).count()==0 for model in (MoneyTransaction,AccountTransfer,CashReconciliation,JournalEntry))
def test_legacy_hold_cannot_claim_active_identity_and_inactive_cannot_reuse(ctx):
    db,_,client=ctx
    payload={'decision':'reuse','account_id':22,'key':'pool_money','reason':'Fictional checked','verified':True}
    assert client.post(PATH+'/review-existing',headers=h(1),json=payload).status_code==422
    assert client.post(PATH+'/review-existing',headers=h(1),json={**payload,'decision':'legacy_hold'}).status_code==422
    assert db.query(AuditEvent).count()==0
