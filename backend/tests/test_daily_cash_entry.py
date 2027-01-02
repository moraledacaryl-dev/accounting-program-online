from datetime import date,datetime,timezone
from decimal import Decimal
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import api_router
from app.api.deps import get_current_user
from app.core.business_clock import business_today
from app.db.database import Base,get_db
from app.models.entities import User,TaxonomyNode,FinancialAccount,MoneyTransaction,ExternalEmployeeReference,AccountTransfer
from app.models.reception_payment import ReceptionPaymentObservation
from app.services.daily_cash_lane import SOURCE

PATH='/api/daily-cash-entry'

@pytest.fixture
def ctx(monkeypatch):
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        owner=User(id=1,username='fictional-owner',full_name='Fictional owner',role='owner',is_active=True,hashed_password='fixture')
        staff=User(id=11,username='fictional-reception',full_name='Fictional receptionist',role='staff',is_active=True,hashed_password='fixture')
        other=User(id=12,username='fictional-other',role='staff',is_active=True,hashed_password='fixture')
        cash=FinancialAccount(id=21,code='FICT-POOL',name='Fictional pool',account_type='cash_drawer',currency='PHP',
            is_active=True,requires_daily_reconciliation=True,requires_physical_count=True,current_balance=100,opening_balance=100)
        vault=FinancialAccount(id=22,code='FICT-VAULT',name='Fictional vault',account_type='safe',currency='PHP',
            is_active=True,requires_daily_reconciliation=True,requires_physical_count=True,current_balance=100,opening_balance=100)
        cat=TaxonomyNode(id=31,module_slug='other_income',module_name='Other Income',category='Fictional pool admissions',
            bucket='Daily admissions',item='Pool cash receipts',is_active=True)
        ref=ExternalEmployeeReference(source_staff_id='101',external_source='hidden_oasis_staff_payroll',
             employee_code='FICT101',active=True,department='Reception')
        db.add_all([owner,staff,other,cash,vault,cat,ref]);db.commit()
        scope={'accounts':{'pool_money':{'id':21,'code':'FICT-POOL','type':'cash_drawer'},
                           'vault':{'id':22,'code':'FICT-VAULT','type':'safe'}},
               'categories':{'pool_sales':{'id':31,'module':'other_income','category':'Fictional pool admissions',
                    'bucket':'Daily admissions','item':'Pool cash receipts'}},
               'staff':{'11':{'username':'fictional-reception','staff_id':'101','department':'Reception','accounts':{'pool_money':['pool_sales']}}},
               'reviewers':{'1':'fictional-owner'}}
        monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON',json.dumps(scope))
        monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_ENABLED','true')
        app=FastAPI();app.include_router(api_router,prefix='/api')
        state={'id':staff.id}
        app.dependency_overrides[get_db]=lambda: db
        app.dependency_overrides[get_current_user]=lambda: db.get(User,state['id'])
        with TestClient(app) as client:
            yield db,client,state,scope
    engine.dispose()

def h(uid):return {'X-Daily-Cash-Operator':str(uid)}

def entry(**changes):return {'business_date':business_today(),'account':'pool_money','category':'pool_sales',
     'receipt_no':'FICT-REC-1','amount':'450.00','note':'Three adult admissions','pool_adults':3,'pool_children':0,**changes}

def test_default_off_scope_and_account_visibility(ctx,monkeypatch):
    _,client,state,_=ctx
    result=client.get(PATH+'/today',headers=h(11))
    assert result.status_code==200,result.text
    assert [a['key'] for a in result.json()['accounts']]==['pool_money']
    assert 'balance' not in result.text.lower()
    assert 'FICT-VAULT' not in result.text
    assert client.get(PATH+'/today',headers=h(12)).status_code==409
    state['id']=12
    assert client.get(PATH+'/today',headers=h(12)).status_code==403
    monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_ENABLED','false')
    assert client.get(PATH+'/today',headers=h(12)).status_code==404

def test_submission_pending_and_idempotent_with_independent_owner_review(ctx):
    db,client,state,_=ctx
    first=client.post(PATH+'/submit',json=entry(),headers=h(11))
    assert first.status_code==200,first.text
    assert first.json()['status']=='pending_approval'
    captured=datetime.fromisoformat(first.json()['captured_at'])
    assert captured.utcoffset()==timezone.utc.utcoffset(captured)
    assert business_today(captured)==first.json()['date']
    assert first.json()['reviewed_at'] is None
    same=client.post(PATH+'/submit',json=entry(),headers=h(11))
    assert same.status_code==200 and same.json()['id']==first.json()['id']
    assert same.json()['captured_at']==first.json()['captured_at']
    assert client.post(PATH+'/submit',json=entry(amount='451.00'),headers=h(11)).status_code==409
    row=db.get(MoneyTransaction,first.json()['id'])
    assert row.external_source==SOURCE and row.journal_entry_id is None
    assert row.category=='Fictional pool admissions' and row.created_by=='fictional-reception'
    assert db.get(FinancialAccount,21).current_balance==100
    assert len(db.execute(select(MoneyTransaction)).scalars().all())==1
    proof={'decision':'approve','receipt_no':'FICT-REC-1','amount':'450.00','reason':'Original fictional receipt and cash checked','pool_adults':3,'pool_children':0}
    assert client.post(PATH+'/owner/'+str(row.id)+'/review',json=proof,headers=h(11)).status_code==403
    state['id']=1
    queue=client.get(PATH+'/today',headers=h(1))
    assert queue.status_code==200 and queue.json()['entries'][0]['id']==row.id
    assert client.post(PATH+'/owner/'+str(row.id)+'/review',json={**proof,'amount':'400.00'},headers=h(1)).status_code==422
    assert client.post(PATH+'/owner/'+str(row.id)+'/review',json={**proof,'pool_adults':2},headers=h(1)).status_code==422
    assert client.post(PATH+'/owner/'+str(row.id)+'/review',json={**proof,'pool_children':None},headers=h(1)).status_code==422
    result=client.post(PATH+'/owner/'+str(row.id)+'/review',json=proof,headers=h(1))
    assert result.status_code==200,result.text
    assert result.json()['status']=='approved'
    assert result.json()['reviewer']=='fictional-owner'
    reviewed=datetime.fromisoformat(result.json()['reviewed_at'])
    assert reviewed.utcoffset()==timezone.utc.utcoffset(reviewed) and reviewed>=captured
    history=client.get(PATH+'/today',headers=h(1)).json()['history']
    assert history[0]['reviewed_at']==result.json()['reviewed_at'] and history[0]['staff']=='fictional-reception'
    db.refresh(row)
    assert db.get(FinancialAccount,21).current_balance==550 and row.journal_entry_id is None
    assert 'verified paid adults=3; paid children=0' in row.notes
    assert client.post(PATH+'/owner/'+str(row.id)+'/review',json=proof,headers=h(1)).status_code==409
    assert db.get(FinancialAccount,21).current_balance==550

@pytest.mark.parametrize('changes,status',[({'account':'vault'},403),({'category':'room_sales'},403),
    ({'category':'cafe_sales'},403),({'category':'cash_vault'},403),({'category':'reconcile'},403),
    ({'amount':'0'},422),({'amount':'NaN'},422),({'receipt_no':''},422),({'business_date':'2000-01-01'},409),
    ({'status':'posted'},422),({'financial_account_id':22},422),({'transaction_at':'2000-01-01T00:00:00Z'},422),({'amount':'1.111'},422),({'pool_adults':None},422),({'pool_adults':0},422)])
def test_reject_unassigned_or_invalid_entries(ctx,changes,status):
    db,client,_,_=ctx
    assert client.post(PATH+'/submit',json=entry(**changes),headers=h(11)).status_code==status
    assert db.execute(select(MoneyTransaction)).scalars().all()==[]

def test_mapping_drift_or_existing_receipt_fails_closed(ctx):
    db,client,_,_=ctx
    db.add(MoneyTransaction(transaction_date=business_today(),direction='in',financial_account_id=22,
                            amount=450,reference_no='fict-rec-1',status='posted'))
    db.commit()
    assert client.post(PATH+'/submit',json=entry(),headers=h(11)).status_code==409
    db.get(TaxonomyNode,31).is_active=False;db.commit()
    assert client.get(PATH+'/today',headers=h(11)).status_code==503
    db.get(TaxonomyNode,31).is_active=True
    db.get(FinancialAccount,21).code='CHANGED';db.commit()
    assert client.post(PATH+'/submit',json=entry(receipt_no='different'),headers=h(11)).status_code==503


@pytest.mark.parametrize('change', [
    {'direction':'out'}, {'payment_method':'gcash'}, {'external_id':'FICT-CHANGED-IDENTITY'},
    {'posted_at':'2026-12-27'}, {'approved_by':'fictional-owner'},
])
def test_changed_pending_manual_receipt_cannot_post_wrong_direction_or_tender(ctx,change):
    db,client,state,_=ctx
    # Choose small receipts so an erroneous money-out would otherwise pass
    # the available balance guard, rather than merely failing for no cash.
    first=client.post(PATH+'/submit',json=entry(amount='50.00'),headers=h(11))
    assert first.status_code==200,first.text
    row=db.get(MoneyTransaction,first.json()['id'])
    for key,value in change.items():setattr(row,key,value)
    db.commit()
    state['id']=1
    proof={'decision':'approve','receipt_no':'FICT-REC-1','amount':'50.00',
        'reason':'Independent original fictional receipt checked','pool_adults':3,'pool_children':0}
    assert client.get(PATH+'/today',headers=h(1)).json()['entries'][0]['type']=='Intake'
    result=client.post(PATH+'/owner/'+str(row.id)+'/review',json=proof,headers=h(1))
    assert result.status_code==409 and 'Original cash receipt direction or source evidence' in result.json()['detail']
    assert db.get(MoneyTransaction,row.id).status=='pending_approval'
    assert db.get(FinancialAccount,21).current_balance==100
    assert db.query(MoneyTransaction).count()==1


def test_generic_cashflow_cannot_bypass_pending_review(ctx):
    db,client,state,_=ctx
    row=client.post(PATH+'/submit',json=entry(),headers=h(11)).json()
    assert row['status']=='pending_approval'
    state['id']=1
    assert client.post('/api/cashflow/transactions/'+str(row['id'])+'/approve',json={'reason':'bypass'}).status_code==409
    assert client.delete('/api/cashflow/transactions/'+str(row['id'])).status_code==409
    assert client.put('/api/cashflow/transactions/'+str(row['id']),json={'status':'posted'}).status_code==409
    assert db.get(FinancialAccount,21).current_balance==100
    assert db.get(MoneyTransaction,row['id']).status=='pending_approval'


def insert_online_evidence(db, receipt, request):
    # Fictional isolated evidence: no MoneyTransaction or ledger effects.
    record=ReceptionPaymentObservation(actor_id=11,canonical_staff_id='101',actor_display_name='Fictional receptionist',
        request_key=request,payload_hash='FICT-'+request,business_date=date.fromisoformat(business_today()),method='gcash',
        amount=Decimal('450.00'),issuer_receipt_no=receipt,normalized_receipt_no='FICTREC1',
        online_reference='FICT-ONLINE',normalized_online_reference='FICTONLINE',status='unconfirmed',revision=1)
    db.add(record);db.commit()


def test_online_evidence_hold_before_cash_submission(ctx,monkeypatch):
    db,client,state,_=ctx
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED','false')
    insert_online_evidence(db,'FICT REC 1','00000000-0000-4000-8000-000000000001')
    assert client.get('/api/reception-payment-observations/own',headers={'X-Payment-Operator':'11'}).status_code==404
    assert client.post(PATH+'/submit',json=entry(),headers=h(11)).status_code==409
    assert db.get(FinancialAccount,21).current_balance==100
    assert db.execute(select(MoneyTransaction)).scalars().all()==[]
    assert client.post(PATH+'/submit',json=entry(receipt_no='FICT-REC-2'),headers=h(11)).status_code==200



@pytest.mark.parametrize('alias', ['FICT REC 1','fict.rec.1','FICT/REC/1'])
def test_manual_cash_receipt_alias_cannot_create_second_pending_entry(ctx,alias):
    db,client,state,_=ctx
    first=client.post(PATH+'/submit',json=entry(),headers=h(11))
    assert first.status_code==200
    same=client.post(PATH+'/submit',json=entry(),headers=h(11))
    assert same.status_code==200 and same.json()['id']==first.json()['id']
    alias_result=client.post(PATH+'/submit',json=entry(receipt_no=alias),headers=h(11))
    assert alias_result.status_code==409,alias_result.text
    assert db.query(MoneyTransaction).count()==1
    assert db.get(FinancialAccount,21).current_balance==100
    assert client.post(PATH+'/submit',json=entry(receipt_no='FICT-REC-2'),headers=h(11)).status_code==200


@pytest.mark.parametrize('kind',['ledger','transfer'])
def test_late_normalized_reference_conflict_holds_manual_cash_approval(ctx,kind):
    db,client,state,_=ctx
    first=client.post(PATH+'/submit',json=entry(),headers=h(11))
    assert first.status_code==200,first.text
    pending=db.get(MoneyTransaction,first.json()['id'])
    if kind=='ledger':
        db.add(MoneyTransaction(transaction_date=business_today(),direction='in',financial_account_id=22,
            amount=10,reference_no='FICT.REC.1',status='posted'))
    else:
        db.add(AccountTransfer(transfer_date=business_today(),from_account_id=22,to_account_id=21,
            amount=10,reference_no='FICT REC 1',status='posted'))
    db.commit()
    state['id']=1
    proof={'decision':'approve','receipt_no':'FICT-REC-1','amount':'450.00',
        'reason':'Independent fictional check','pool_adults':3,'pool_children':0}
    result=client.post(PATH+'/owner/'+str(pending.id)+'/review',json=proof,headers=h(1))
    assert result.status_code==409 and 'Another record' in result.json()['detail']
    assert db.get(MoneyTransaction,pending.id).status=='pending_approval'
    assert db.get(FinancialAccount,21).current_balance==100


def test_online_evidence_hold_at_cash_approval(ctx):
    db,client,state,_=ctx
    pending=client.post(PATH+'/submit',json=entry(),headers=h(11))
    assert pending.status_code==200,pending.text
    insert_online_evidence(db,'FICT.REC.1','00000000-0000-4000-8000-000000000002')
    state['id']=1
    proof={'decision':'approve','receipt_no':'FICT-REC-1','amount':'450.00','reason':'Independent fictional check','pool_adults':3,'pool_children':0}
    assert client.post(PATH+'/owner/'+str(pending.json()['id'])+'/review',json=proof,headers=h(1)).status_code==409
    assert db.get(FinancialAccount,21).current_balance==100
    assert db.get(MoneyTransaction,pending.json()['id']).status=='pending_approval'
