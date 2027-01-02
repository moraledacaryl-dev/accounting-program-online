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


def test_opening_closing_denomination_evidence_and_retry(ctx):
    db,client,state,_=ctx
    values={'bill_100':1,'coin_025':1,'coin_001':2}
    p=opening(amount='100.27',denomination_counts=values)
    first=client.post(P+'/open',headers=h(11),json=p)
    assert first.status_code==200,first.text
    rid=first.json()['id']
    assert first.json()['opening_denominations']==values
    assert client.post(P+'/open',headers=h(11),json=p).json()['id']==rid
    same_value={'bill_50':2,'coin_025':1,'coin_001':2}
    assert client.post(P+'/open',headers=h(11),json={**p,'denomination_counts':same_value}).status_code==409
    assert client.post(P+f'/{rid}/close',headers=h(11),json=closing(amount='20',denomination_counts={'bill_20':2})).status_code==422
    q=closing(amount='20.05',denomination_counts={'bill_20':1,'coin_005':1})
    result=client.post(P+f'/{rid}/close',headers=h(11),json=q)
    assert result.status_code==200,result.text
    assert result.json()['closing_denominations']==q['denomination_counts']
    assert client.post(P+f'/{rid}/close',headers=h(11),json={**q,'denomination_counts':{'coin_20':1,'coin_005':1}}).status_code==409
    state['id']=1
    review=client.post(P+f'/{rid}/review',headers=h(1),json={'decision':'verified','opening':'100.27','closing':'20.05','reason':'Independent physical check'})
    assert review.status_code==200,review.text
    assert review.json()['opening_denominations']==values
    assert db.get(CashCustodyObservation,rid).closing_denominations==q['denomination_counts']
    assert db.query(MoneyTransaction).count()==db.query(AccountTransfer).count()==db.query(CashReconciliation).count()==0



@pytest.mark.parametrize('change',[
    {'opening_denominations':{'bill_50':1}},
    {'closing_denominations':{'bill_100':2}},
    {'closing_denominations':{'bill_250':1}},
    {'closing_denominations':{'bill_100':True}},
    {'opened_at':'2027-01-01T00:00:00'}, # no timezone
    {'closing_business_date':'2000-01-01'},
])
def test_owner_cannot_verify_conflicting_persisted_count_evidence(ctx,change):
    db,client,state,_=ctx
    first=client.post(P+'/open',headers=h(11),json=opening(denomination_counts={'bill_100':1}))
    assert first.status_code==200,first.text
    rid=first.json()['id']
    closed=client.post(P+f'/{rid}/close',headers=h(11),json=closing(
        denomination_counts={'bill_100':2,'bill_50':1}))
    assert closed.status_code==200,closed.text
    row=db.get(CashCustodyObservation,rid)
    # Fictional historically inconsistent stored proof. Owner can document
    # the hold, but retyping the displayed totals cannot certify it.
    for name,value in change.items():setattr(row,name,value)
    db.commit()
    state['id']=1
    path=P+f'/{rid}/review'
    result=client.post(path,headers=h(1),json={'decision':'verified','opening':'100','closing':'250',
        'reason':'Independent physical check'})
    assert result.status_code==409 and 'Stored physical count' in result.json()['detail']
    assert db.get(CashCustodyObservation,rid).review_decision is None
    held=client.post(path,headers=h(1),json={'decision':'held','reason':'Conflicting original count requires review'})
    assert held.status_code==200 and held.json()['status']=='Needs review'
    assert db.query(MoneyTransaction).count()==db.query(AccountTransfer).count()==db.query(CashReconciliation).count()==0


@pytest.mark.parametrize('counts',[{'bill_100':-1},{'bill_100':1.5},{'bill_100':'1'},{'bill_100':True},{'unknown':1},{}])
def test_invalid_denomination_counts(ctx,counts):
    db,client,_,_=ctx
    assert client.post(P+'/open',headers=h(11),json=opening(denomination_counts=counts)).status_code==422
    assert db.query(CashCustodyObservation).count()==0


@pytest.mark.parametrize('decision', ['held', 'verified'])
def test_overnight_review_visible_on_review_day_and_hold_survives_rollover(ctx,monkeypatch,decision):
    from app.services import cash_custody as custody
    db,client,state,_=ctx
    def at(utc):
        instant=datetime.fromisoformat(utc+'+00:00')
        monkeypatch.setattr(custody,'now',lambda:instant)
        monkeypatch.setattr(custody,'business_today',lambda value=None:business_today(value or instant))

    at('2026-12-27T15:50:00')
    row=client.post(P+'/open',headers=h(11),json=opening(business_date='2026-12-27')).json()
    at('2026-12-27T16:10:00')
    closed=client.post(P+f"/{row['id']}/close",headers=h(11),json=closing(business_date='2026-12-28')).json()
    assert closed['closing_business_date']=='2026-12-28'
    at('2026-12-28T16:05:00')
    state['id']=1
    def entries():
        return client.get(P+'/today',headers=h(state['id'])).json()['entries']
    assert entries()[0]['status']=='Awaiting owner review'
    path=P+f"/{row['id']}/review"
    proof={'decision':decision,'reason':'Fictional check','opening':'100','closing':'250'}
    snapshot={k:closed[k] for k in ('account','business_date','closing_business_date','closed_at')}
    snapshot['review_date']='2026-12-29'
    for key,value in [('account','vault'),('business_date','2026-12-26'),('closing_business_date','2026-12-27'),
                      ('closed_at','2026-12-27T16:12:00+00:00'),('review_date','2026-12-28')]:
        stale={**proof,'snapshot':{**snapshot,key:value}}
        assert client.post(path,headers=h(1),json=stale).status_code==409
        assert entries()[0]['reviewed_at'] is None
    proof['snapshot']=snapshot
    result=client.post(path,headers=h(1),json=proof)
    assert result.status_code==200,result.text
    assert entries()==[result.json()]
    assert client.post(path,headers=h(1),json=proof).status_code==409
    at('2026-12-29T16:00:00')
    assert entries()==([result.json()] if decision=='held' else [])
    state['id']=11
    assert entries()==[]
    assert db.execute(select(CashReconciliation)).scalars().all()==[]


def _fictional_transfer(day, **changes):
    # Exact POS v2 _push_transfer wire, with fictional drawer identities.
    return {'transfer_date': day, 'from_account_id': 22, 'to_account_id': 24,
            'amount': 50.0, 'reference_no': 'FICTIONAL-MOVE',
            'notes': 'Fictional drawer handover', 'status': 'posted',
            'auto_post_accounting': False, 'allow_overdraw': True,
            'external_source': 'dedicated_pos_cloud',
            'external_id': 'cash-transfer:12345678-1234-1234-1234-123456789012',
            **changes}


@pytest.mark.parametrize('change', [
    {'amount': 51.0}, {'from_account_id': 23}, {'to_account_id': 25},
    {'transfer_date': '2026-01-01'}, {'reference_no': 'CHANGED'},
    {'notes': 'Changed reason'},
])
def test_pos_transfer_replay_rejects_changed_documentary_evidence(ctx, change):
    from fastapi import HTTPException
    from app.api.integrations_pos_review import transfer
    from app.models.entities import IntegrationReviewItem
    db, _, _, _ = ctx
    body = _fictional_transfer(business_today())
    first = transfer(body, db, None)
    assert first['financial_effect'] == 'reference_only'
    assert transfer(dict(reversed(list(body.items()))), db, None)['id'] == first['id']
    with pytest.raises(HTTPException) as exc:
        transfer({**body, **change}, db, None)
    assert exc.value.status_code == 400
    assert db.query(IntegrationReviewItem).count() == 1
    assert db.query(AccountTransfer).count() == db.query(MoneyTransaction).count() == 0


def test_independent_verified_shift_counts_cannot_certify_specific_pos_transfer(ctx):
    from app.api.integrations_pos_review import transfer
    from app.services.pos_transfer_custody_hold import inspect_transfer_custody
    db, client, state, _ = ctx
    day = business_today()
    receipt = transfer(_fictional_transfer(day), db, None)
    first = inspect_transfer_custody(db, receipt['id'])
    assert first['state'] == 'held' and not first['complete']
    assert first['receipt'] == 'documentary_transfer_review'
    assert first['reason'] == 'missing_or_ambiguous_verified_shift_counts'

    # Actual separately assigned actors capture and close their own physical
    # counts; owner independently checks each count. Deltas match perfectly.
    ids = []
    for actor, box, key, balance in [
        (11, 'reception_drawer', UUID, '50.00'),
        (12, 'bar_till', '22345678-1234-1234-1234-123456789012', '150.00'),
    ]:
        state['id'] = actor
        start = client.post(P+'/open', headers=h(actor), json=opening(account=box, request_key=key))
        assert start.status_code == 200, start.text
        rid = start.json()['id']
        ids.append(rid)
        finish = client.post(P+f'/{rid}/close', headers=h(actor), json=closing(amount=balance))
        assert finish.status_code == 200, finish.text
        state['id'] = 1
        check = client.post(P+f'/{rid}/review', headers=h(1), json={
            'decision': 'verified', 'opening': '100.00', 'closing': balance,
            'reason': 'Independent shift-count check'})
        assert check.status_code == 200, check.text

    evidence = inspect_transfer_custody(db, receipt['id'])
    assert evidence['receipt'] == 'documentary_transfer_review'
    assert evidence['shift_counts'] == 'independent_verified_shift_counts_only'
    assert evidence['transfer_custody'] == 'unverified'
    assert evidence['reason'] == 'transfer_specific_before_after_and_receipt_missing'
    assert evidence['state'] == 'held' and evidence['complete'] is False
    assert db.query(AccountTransfer).count() == db.query(MoneyTransaction).count() == 0
    assert db.query(CashReconciliation).count() == 0


@pytest.mark.parametrize('changes', [
    {'external_id': 'LEGACY-TRANSFER'}, {'from_account_id': 24},
    {'amount': -50.0}, {'transfer_date': 'not-a-date'},
    {'auto_post_accounting': True},
])
def test_transfer_custody_proof_holds_unverified_identity(ctx, changes):
    from app.api.integrations_pos_review import transfer
    from app.services.pos_transfer_custody_hold import inspect_transfer_custody
    db, _, _, _ = ctx
    receipt = transfer(_fictional_transfer(business_today(), **changes), db, None)
    result = inspect_transfer_custody(db, receipt['id'])
    assert result['complete'] is False and result['receipt'] == 'unverified'
    assert db.query(AccountTransfer).count() == db.query(MoneyTransaction).count() == 0
