from datetime import datetime
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app.api import api_router
from app.api.deps import get_current_user
from app.core.business_clock import business_today
from app.db.database import Base,get_db
from app.models.entities import User,FinancialAccount,ExternalEmployeeReference,MoneyTransaction,AccountTransfer,CashReconciliation
from app.models.cash_custody import CashCustodyObservation

P='/api/cash-custody'
BOXES=['vault','reception_drawer','cafe_till','bar_till','chiller','pool_money']
UUID='12345678-1234-1234-1234-123456789012'
@pytest.fixture
def ctx(monkeypatch):
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for i,name,role,dept in [(1,'owner','owner',None),(11,'rec','staff','Reception'),(12,'bar','staff','Bar'),(13,'second','staff','Reception')]:
            db.add(User(id=i,username='fictional-'+name,full_name=name,role=role,is_active=True,hashed_password='fixture'))
            if dept:db.add(ExternalEmployeeReference(source_staff_id=str(i),external_source='hidden_oasis_staff_payroll',employee_code='FIC'+str(i),active=True,department=dept))
        boxes={}
        for i,key in enumerate(BOXES,21):
            code='FICT-'+key;kind='safe' if key=='vault' else 'cash_drawer'
            boxes[key]={'id':i,'code':code,'type':kind}
            db.add(FinancialAccount(id=i,code=code,name='Fictional '+key,account_type=kind,currency='PHP',is_active=True,requires_daily_reconciliation=True,requires_physical_count=True,current_balance=100,opening_balance=100))
        db.commit()
        scope={'accounts':boxes,'staff':{'11':{'username':'fictional-rec','staff_id':'11','department':'Reception','accounts':['vault','reception_drawer','chiller','pool_money']},
             '12':{'username':'fictional-bar','staff_id':'12','department':'Bar','accounts':['bar_till']},
             '13':{'username':'fictional-second','staff_id':'13','department':'Reception','accounts':['pool_money']}},'reviewers':{'1':'fictional-owner'}}
        monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_SCOPE_JSON',json.dumps(scope))
        monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_ENABLED','true')
        app=FastAPI();app.include_router(api_router,prefix='/api')
        state={'id':11}
        app.dependency_overrides[get_db]=lambda:db
        app.dependency_overrides[get_current_user]=lambda:db.get(User,state['id'])
        with TestClient(app) as client:yield db,client,state,scope
    engine.dispose()
def h(i):return {'X-Cash-Custody-Operator':str(i)}
def opening(**changes):return {'account':'pool_money','amount':'100.00','business_date':business_today(),'note':'Actual opening count','request_key':UUID,**changes}
def closing(**changes):return {'amount':'250.00','business_date':business_today(),'note':'No outstanding issue',**changes}

def test_per_box_separate_identity_owner_proof_no_posting(ctx):
    db,client,state,_=ctx
    today=client.get(P+'/today',headers=h(11));assert today.status_code==200,today.text
    assert {b['key'] for b in today.json()['boxes']}=={'vault','reception_drawer','chiller','pool_money'}
    assert 'balance' not in today.text.lower() and 'bar_till' not in today.text
    first=client.post(P+'/open',headers=h(11),json=opening());assert first.status_code==200,first.text
    rid=first.json()['id'];assert first.json()['opening']=='100.00'
    assert datetime.fromisoformat(first.json()['opened_at']).utcoffset().total_seconds()==0
    assert client.post(P+'/open',headers=h(11),json=opening()).json()['id']==rid
    assert client.post(P+'/open',headers=h(11),json=opening(amount='99')).status_code==409
    assert client.post(P+'/open',headers=h(11),json=opening(account='bar_till')).status_code==403
    assert client.post(P+'/open',headers=h(11),json=opening(account='vault',request_key='22345678-1234-1234-1234-123456789012')).status_code==200
    state['id']=13
    assert client.get(P+'/today',headers=h(13)).json()['boxes'][0]['state']=='In use'
    assert '100.00' not in client.get(P+'/today',headers=h(13)).text
    assert client.post(P+'/open',headers=h(13),json=opening()).status_code==409
    assert client.post(P+f'/{rid}/close',headers=h(13),json=closing()).status_code==404
    state['id']=11
    assert client.get(P+'/today',headers=h(13)).status_code==409
    result=client.post(P+f'/{rid}/close',headers=h(11),json=closing());assert result.status_code==200,result.text
    assert result.json()['status']=='Awaiting owner review'
    assert client.post(P+f'/{rid}/close',headers=h(11),json=closing()).json()['closed_at']==result.json()['closed_at']
    assert client.post(P+f'/{rid}/close',headers=h(11),json=closing(amount='249')).status_code==409
    proof={'decision':'verified','opening':'100','closing':'250','reason':'Independent actual count evidence checked'}
    assert client.post(P+f'/{rid}/review',headers=h(11),json=proof).status_code==403
    state['id']=1
    assert client.post(P+f'/{rid}/review',headers=h(1),json={**proof,'closing':'251'}).status_code==422
    review=client.post(P+f'/{rid}/review',headers=h(1),json=proof);assert review.status_code==200,review.text
    assert review.json()['status']=='Verified' and review.json()['reviewer']=='fictional-owner'
    assert client.post(P+f'/{rid}/review',headers=h(1),json=proof).status_code==409
    assert db.execute(select(MoneyTransaction)).scalars().all()==[]
    assert db.execute(select(AccountTransfer)).scalars().all()==[]
    assert db.execute(select(CashReconciliation)).scalars().all()==[]
    assert all(a.current_balance==100 for a in db.execute(select(FinancialAccount)).scalars())
    assert db.get(CashCustodyObservation,rid).active_account_id is None

@pytest.mark.parametrize('change,expected',[({'amount':'-1'},422),({'amount':'1.111'},422),({'amount':'NaN'},422),
 ({'business_date':'2000-01-01'},409),({'account':'bank'},403),({'opened_at':'2000-01-01'},422)])
def test_invalid(ctx,change,expected):
    db,client,_,_=ctx
    assert client.post(P+'/open',headers=h(11),json=opening(**change)).status_code==expected
    assert db.execute(select(CashCustodyObservation)).scalars().all()==[]

def test_zero_and_default_off_identity_change(ctx,monkeypatch):
    db,client,state,scope=ctx
    first=client.post(P+'/open',headers=h(11),json=opening(amount='0'));assert first.status_code==200,first.text
    row=db.get(User,11);row.must_change_password=True;db.commit()
    assert client.get(P+'/today',headers=h(11)).status_code==403
    row.must_change_password=False;db.commit()
    scope['accounts']['pool_money']['code']='DRIFT'
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_SCOPE_JSON',json.dumps(scope))
    assert client.get(P+'/today',headers=h(11)).status_code==503
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_ENABLED','false')
    assert client.get(P+'/today',headers=h(11)).status_code==404
