from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
import base64

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.models
from app.api import reception_payment_observations as api
from app.api.deps import get_current_user
from app.db.database import Base, get_db
from app.models.entities import ExternalEmployeeReference, FinancialAccount, MoneyTransaction, Record, JournalEntry, CashReconciliation
from app.models.reception_payment import ReceptionPaymentObservation as Observation, ReceptionPaymentDecision
from app.services import reception_payment_observation as svc
from app.services.reception_daily_scope import STAFF_SOURCE


@pytest.fixture
def context(monkeypatch):
    engine=create_engine('sqlite://',poolclass=StaticPool,connect_args={'check_same_thread':False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        drawer=FinancialAccount(code='TEST-RECEPTION',name='Fictional drawer',account_type='cash_drawer',
            currency='PHP',is_active=True,requires_daily_reconciliation=True,requires_physical_count=True)
        db.add_all([drawer,
            FinancialAccount(id=501,code='TEST-GCASH',name='Fictional GCash',account_type='ewallet',subtype='gcash',currency='PHP',is_active=True,requires_physical_count=False,current_balance=99999),
            FinancialAccount(id=502,code='TEST-BANK',name='Fictional bank',account_type='bank',currency='PHP',is_active=True,requires_physical_count=False)])
        for uid,role in [(11,'front_desk'),(12,'owner'),(13,'admin'),(14,'front_desk'),(15,'front_desk')]:
            db.add(UserFixture(uid,role))
        for sid in ('101','102'):
            db.add(ExternalEmployeeReference(external_source=STAFF_SOURCE,source_staff_id=sid,
                employee_code=f'TEST-{sid}',display_name='Fictional staff',department='Reception',
                primary_department='Front Desk',active=True))
        db.commit()
        monkeypatch.setenv('ACCOUNTING_RECEPTION_DAILY_SCOPE_ENABLED','true')
        monkeypatch.setenv('ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID',str(drawer.id))
        monkeypatch.setenv('ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE',drawer.code)
        monkeypatch.setenv('ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON','{"11":"101","14":"102"}')
        monkeypatch.setenv('ACCOUNTING_RECEPTION_DAILY_REVIEWER_IDS_JSON','["12"]')
        monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED','true')
        monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON','{"501":"TEST-GCASH","502":"TEST-BANK"}')
        monkeypatch.setattr(svc,'business_today',lambda:'2026-12-27')
        monkeypatch.setattr(svc,'scan_quarantined_file',lambda _path:None) # fictional test fixture, not production
        yield db,drawer
    engine.dispose()


def UserFixture(uid,role):
    from app.models.entities import User
    return User(id=uid,username=f'fictional-{uid}',role=role,hashed_password='not-a-real-password',
                is_active=True,must_change_password=False)


def payload(**kw):
    raw=dict(request_key=uuid4(),payment_date=date(2026,12,26),method='gcash',amount=Decimal('250.25'),
             issuer_receipt_no='R-TEST-01',online_reference='G-TEST-01',booking_reference='B-TEST-11',
             folio_reference='F-TEST-22',note='Fictional receipt')
    raw.update(kw)
    return svc.PaymentInput(**raw)


def decision(**kw):
    raw=dict(expected_revision=1,action='confirm_online_credit',reason='Owner checked fictional GCash statement',
             credit_date=date(2026,12,26),credit_amount=Decimal('250.25'),credit_reference='G-TEST-01',receiving_account_id=501)
    raw.update(kw)
    return svc.DecisionInput(**raw)


def reject(status,callback):
    with pytest.raises(HTTPException) as ex:
        callback()
    assert ex.value.status_code==status


def test_default_off_exact_scope_and_no_admin_bypass(context,monkeypatch):
    db,_=context
    monkeypatch.delenv('ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED')
    reject(404,lambda:svc.submit_observation(db,11,payload()))
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED','true')
    for uid in (12,13,15):
        reject(403,lambda uid=uid:svc.submit_observation(db,uid,payload()))
    for uid in (11,13,14,15):
        reject(403,lambda uid=uid:svc.list_observations(db,uid,owner=True))
    assert not svc.list_observations(db,12,owner=True)
    from app.models.entities import User
    db.get(User,11).must_change_password=True
    db.commit()
    reject(403,lambda:svc.submit_observation(db,11,payload()))


def test_submission_idempotent_and_individual_visibility(context):
    db,_=context
    p=payload()
    first=svc.submit_observation(db,11,p)
    assert first['status']=='unconfirmed'
    assert first['issuer_receipt_no']=='R-TEST-01' and first['online_reference']=='G-TEST-01'
    assert first['amount']=='250.25' and first['folio_reference']=='F-TEST-22'
    assert svc.submit_observation(db,11,p)['id']==first['id']
    reject(409,lambda:svc.submit_observation(db,11,p.model_copy(update={'amount':Decimal('251.25')})))
    reject(409,lambda:svc.submit_observation(db,14,payload()))
    assert svc.list_observations(db,14)==[]
    assert len(svc.list_observations(db,11))==1
    owner=svc.list_observations(db,12,owner=True)[0]
    assert owner['actor_id']==11 and owner['canonical_staff_id']=='101' and owner['actor_display_name']=='Fictional staff'
    assert 'actor_id' not in svc.list_observations(db,11)[0]
    reject(403,lambda:svc.owner_detail(db,11,first['id']))
    assert db.query(Observation).count()==1


def test_cash_and_known_source_remain_held_and_missing_reference_requires_photo(context):
    db,_=context
    for source in ('pos','beds24','inventory','accounting'):
        reject(409,lambda source=source:svc.submit_observation(db,11,payload(source=source)))
    reject(409,lambda:svc.submit_observation(db,11,payload(method='cash')))
    reject(422,lambda:svc.submit_observation(db,11,payload(online_reference=None)))
    # Actual PNG header accepted by existing shared file inspector; scan is mocked only for fixture.
    img=b'\x89PNG\r\n\x1a\nfictional-png'
    p=payload(online_reference=None,missing_reference_reason='Reference is not shown',photo_mime='image/png',
              photo_base64=base64.b64encode(img).decode())
    r=svc.submit_observation(db,11,p)
    assert r['has_photo'] and r['online_reference'] is None
    assert svc.photo_for_actor(db,11,r['id'])==(img,'image/png')
    assert svc.photo_for_actor(db,12,r['id'],owner=True)==(img,'image/png')
    reject(404,lambda:svc.photo_for_actor(db,14,r['id']))
    reject(403,lambda:svc.photo_for_actor(db,13,r['id'],owner=True))
    reject(422,lambda:svc.submit_observation(db,11,payload(photo_mime='image/png',photo_base64='YWJj')))
    reject(409,lambda:svc.submit_observation(db,14,p.model_copy(update={'request_key':uuid4(),'issuer_receipt_no':'OTHER'})))


def test_owner_independent_credit_confirmation_history_and_no_posting(context):
    db,drawer=context
    def financial_snapshot():
        return (db.query(MoneyTransaction).count(),db.query(Record).count(),db.query(JournalEntry).count(),
                db.query(CashReconciliation).count(),db.get(FinancialAccount,drawer.id).current_balance)
    before=financial_snapshot()
    r=svc.submit_observation(db,11,payload())
    reject(403,lambda:svc.review_observation(db,11,r['id'],decision()))
    reject(422,lambda:svc.review_observation(db,12,r['id'],decision(credit_amount=Decimal('250.00'))))
    reject(409,lambda:svc.review_observation(db,12,r['id'],decision(credit_reference='OTHER-REF')))
    flagged=svc.review_observation(db,12,r['id'],decision(action='flag',reason='Not yet visible',
        credit_date=None,credit_amount=None,credit_reference=None,receiving_account_id=None))
    assert flagged['status']=='discrepancy' and flagged['revision']==2
    reject(409,lambda:svc.review_observation(db,12,r['id'],decision()))
    confirmed=svc.review_observation(db,12,r['id'],decision(expected_revision=2))
    assert confirmed['status']=='received_pending_posting' and confirmed['reviewer_id']==12
    assert confirmed['receiving_account_id']==501 and confirmed['receiving_account_code']=='TEST-GCASH'
    assert 'receiving_account_id' not in svc.list_observations(db,11)[0]
    d=svc.owner_detail(db,12,r['id'])
    assert [x['action'] for x in d['review_history']]==['flag','confirm_online_credit']
    assert all(x['reviewer_id']==12 for x in d['review_history'])
    reject(409,lambda:svc.review_observation(db,12,r['id'],decision(expected_revision=3)))
    assert financial_snapshot()==before


def test_existing_source_exact_reference_holds_and_only_exact_link(context):
    db,drawer=context
    original=MoneyTransaction(direction='in',financial_account_id=501,amount=250.25,
        module='rooms',transaction_date='2026-12-26',payment_method='gcash',reference_no='G-TEST-01',
        status='posted',external_source='beds24',external_id='FICTIONAL-TEST-001')
    same_amount=MoneyTransaction(direction='in',financial_account_id=501,amount=250.25,
        transaction_date='2026-12-26',payment_method='gcash',reference_no='OTHER-SAME-AMOUNT',status='posted')
    db.add_all([original,same_amount]);db.commit()
    r=svc.submit_observation(db,11,payload())
    assert r['status']=='discrepancy'
    assert [x['id'] for x in svc.owner_detail(db,12,r['id'])['existing_payment_candidates']]==[original.id]
    reject(409,lambda:svc.review_observation(db,12,r['id'],decision()))
    reject(409,lambda:svc.review_observation(db,12,r['id'],decision(action='link_existing',existing_transaction_id=same_amount.id)))
    linked=svc.review_observation(db,12,r['id'],decision(action='link_existing',existing_transaction_id=original.id))
    assert linked['status']=='linked_existing' and linked['existing_transaction_id']==original.id
    assert db.query(MoneyTransaction).count()==2



@pytest.mark.parametrize('conflict',['ledger_alias','duplicate_observation'])
def test_owner_existing_link_holds_non_unique_original_credit(context,conflict):
    db,_=context
    original=MoneyTransaction(direction='in',financial_account_id=501,amount=250.25,
        module='rooms',transaction_date='2026-12-26',payment_method='gcash',
        reference_no='G-TEST-01',status='posted')
    db.add(original);db.commit()
    actor={'id':11}
    app=FastAPI()
    app.include_router(api.router,prefix='/reception-payment-observations')
    app.dependency_overrides[get_current_user]=lambda:SimpleNamespace(id=actor['id'])
    app.dependency_overrides[get_db]=lambda:db
    path='/reception-payment-observations'
    with TestClient(app) as c:
        c.headers['X-Payment-Operator']='11'
        submitted=c.post(path+'/submit',json=payload().model_dump(mode='json'))
        assert submitted.status_code==200 and submitted.json()['status']=='discrepancy'
        oid=submitted.json()['id']
        if conflict=='ledger_alias':
            db.add(MoneyTransaction(direction='in',financial_account_id=502,amount=10,
                transaction_date='2026-12-25',payment_method='bank_transfer',
                reference_no='g test 01',status='posted'))
            db.commit()
        else:
            actor['id']=14
            c.headers['X-Payment-Operator']='14'
            duplicate=c.post(path+'/submit',json=payload(payment_date=date(2026,12,25),
                issuer_receipt_no='R-OTHER-02').model_dump(mode='json'))
            assert duplicate.status_code==200 and duplicate.json()['status']=='discrepancy'
        actor['id']=12
        c.headers['X-Payment-Operator']='12'
        before=(db.query(MoneyTransaction).count(),db.query(Observation).count(),db.query(ReceptionPaymentDecision).count())
        result=c.post(f'{path}/owner/{oid}/review',json=decision(action='link_existing',
            existing_transaction_id=original.id).model_dump(mode='json'))
        assert result.status_code==409 and 'Another ledger entry or observation' in result.json()['detail']
        detail=c.get(f'{path}/owner/{oid}').json()
        assert detail['status']=='discrepancy' and detail['revision']==1
        assert not detail['review_history']
        assert before==(db.query(MoneyTransaction).count(),db.query(Observation).count(),db.query(ReceptionPaymentDecision).count())


def test_cross_date_duplicate_hold_no_amount_only_match(context):
    db,_=context
    first=svc.submit_observation(db,11,payload())
    second=svc.submit_observation(db,14,payload(payment_date=date(2026,12,25),issuer_receipt_no='R-TEST-02'))
    assert second['status']=='discrepancy'
    reject(409,lambda:svc.review_observation(db,12,first['id'],decision()))
    unrelated=svc.submit_observation(db,14,payload(issuer_receipt_no='R-TEST-03',online_reference='OTHER-CREDIT'))
    assert unrelated['status']=='unconfirmed'


def test_http_contract_uses_authenticated_actor_and_scoped_queue(context):
    db,_=context
    actor={'id':11}
    app=FastAPI()
    app.include_router(api.router,prefix='/reception-payment-observations')
    app.dependency_overrides[get_current_user]=lambda:SimpleNamespace(id=actor['id'])
    app.dependency_overrides[get_db]=lambda:db
    with TestClient(app) as c:
        path='/reception-payment-observations'
        p=payload().model_dump(mode='json')
        assert c.get(path+'/own').status_code==409
        c.headers['X-Payment-Operator']='11'
        assert c.post(path+'/submit',json={**p,'actor_id':12}).status_code==422
        resp=c.post(path+'/submit',json=p)
        assert resp.status_code==200 and resp.headers['cache-control']=='no-store, private'
        assert c.get(path+'/owner').status_code==403
        assert c.get(path+'/owner/destinations').status_code==403
        assert c.get(path+'/own').json()[0]['status']=='unconfirmed'
        actor['id']=14
        assert c.get(path+'/own').status_code==409
        assert c.post(path+'/submit',json=p).status_code==409
        c.headers['X-Payment-Operator']='14'
        assert c.get(path+'/own').json()==[]
        actor['id']=12
        assert c.get(path+'/owner').status_code==409
        assert c.post(path+'/owner/'+str(resp.json()['id'])+'/review',json=decision().model_dump(mode='json')).status_code==409
        c.headers['X-Payment-Operator']='12'
        assert c.get(path+'/owner?status=unconfirmed&method=gcash').json()[0]['actor_id']==11
        dest=c.get(path+'/owner/destinations').json()
        assert len(dest)==2 and all(set(x)=={'id','code','name','method'} for x in dest)
        assert c.get(path+'/own').status_code==403
        assert c.post(path+'/owner/'+str(resp.json()['id'])+'/review',json=decision().model_dump(mode='json')).json()['status']=='received_pending_posting'


def test_exact_destination_and_optional_historical_receipt(context,monkeypatch):
    db,_=context
    staff=svc.submit_observation(db,11,payload(issuer_receipt_no=None))
    assert staff['issuer_receipt_no'] is None
    assert 'receiving_account_id' not in staff and 'receiving_account_code' not in staff
    reject(403,lambda:svc.owner_destinations(db,11))
    options=svc.owner_destinations(db,12)
    assert {x['id'] for x in options}=={501,502}
    assert all(set(x)=={'id','code','name','method'} for x in options)
    reject(422,lambda:svc.review_observation(db,12,staff['id'],decision(receiving_account_id=None)))
    reject(422,lambda:svc.review_observation(db,12,staff['id'],decision(receiving_account_id=502)))
    reject(422,lambda:svc.review_observation(db,12,staff['id'],decision(receiving_account_id=9999)))
    db.get(FinancialAccount,501).is_active=False
    db.commit()
    reject(503,lambda:svc.owner_destinations(db,12))
    db.get(FinancialAccount,501).is_active=True;db.commit()
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON','{"501":"WRONG-CODE"}')
    reject(503,lambda:svc.owner_destinations(db,12))
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON','{"502":"TEST-BANK"}')
    reject(503,lambda:svc.submit_observation(db,11,payload(issuer_receipt_no=None,online_reference='MISSING-GCASH-ACCOUNT')))
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON','{"501":"TEST-GCASH","502":"TEST-BANK"}')
    linked=svc.review_observation(db,12,staff['id'],decision())
    assert linked['receiving_account_code']=='TEST-GCASH'
    assert svc.owner_detail(db,12,staff['id'])['review_history'][0]['receiving_account_id']==501


def test_short_reference_across_providers_is_held_not_autoconfirmed(context):
    db,_=context
    first=svc.submit_observation(db,11,payload(issuer_receipt_no=None,online_reference='12-34'))
    second=svc.submit_observation(db,14,payload(payment_date=date(2026,12,25),method='bank_transfer',
        issuer_receipt_no=None,online_reference='1234'))
    assert second['status']=='discrepancy'
    reject(409,lambda:svc.review_observation(db,12,first['id'],decision(credit_reference='1234')))
    reject(409,lambda:svc.review_observation(db,12,second['id'],decision(credit_reference='1234',
        credit_date=date(2026,12,25),receiving_account_id=502)))


def test_existing_payment_must_use_verified_receiving_account(context):
    db,_=context
    original=MoneyTransaction(direction='in',financial_account_id=502,amount=250.25,
        module='rooms',transaction_date='2026-12-26',payment_method='gcash',reference_no='G-TEST-01',status='posted')
    db.add(original);db.commit()
    r=svc.submit_observation(db,11,payload())
    reject(409,lambda:svc.review_observation(db,12,r['id'],decision(action='link_existing',existing_transaction_id=original.id)))


def test_independent_named_drawer_and_evidence_routes(context, monkeypatch):
    from app.api import api_router
    from app.models.entities import User, AccountTransfer
    db, drawer = context
    drawer.opening_balance = Decimal("100")
    db.commit()
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BROWSER_USER_IDS", "11")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED", "true")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_KEY", "a9b8c7d6e5f4g3h2j1k0m9n8p7q6r5s4")  # synthetic fixture
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    actor = {"id": 11}
    app.dependency_overrides[get_current_user] = lambda: db.get(User, actor["id"])
    app.dependency_overrides[get_db] = lambda: db
    drawer_path = "/api/reception-transactions/daily-drawer-summary"
    evidence_path = "/api/reception-payment-observations"
    before = (db.query(MoneyTransaction).count(), db.query(Record).count(), db.query(JournalEntry).count(),
              db.query(AccountTransfer).count(), db.query(CashReconciliation).count())
    with TestClient(app) as client:
        client.headers['X-Payment-Operator']='11'
        for browser_enabled, evidence_enabled in ((False, False), (True, False), (False, True), (True, True)):
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BROWSER_ENABLED", str(browser_enabled).lower())
            monkeypatch.setenv("ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED", str(evidence_enabled).lower())
            drawer_result = client.get(drawer_path)
            assert drawer_result.status_code == (200 if browser_enabled else 403), drawer_result.text
            if browser_enabled:
                assert drawer_result.json()["currency"] == "PHP"
                assert drawer_result.json()["expected_cash"] == "100.0000"
                assert drawer_result.headers["cache-control"] == "no-store"
            assert client.get(evidence_path + "/own").status_code == (200 if evidence_enabled else 404)
            assert client.post(drawer_path, json={}).status_code == 405
        monkeypatch.setenv("ACCOUNTING_RECEPTION_DAILY_SCOPE_ENABLED", "false")
        assert client.get(drawer_path).status_code == 200
        assert client.get(evidence_path + "/own").status_code == 404
        monkeypatch.setenv("ACCOUNTING_RECEPTION_DAILY_SCOPE_ENABLED", "true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED", "false")
        assert client.get(drawer_path).status_code == 503
        assert client.get(evidence_path + "/own").status_code == 200
        monkeypatch.setenv("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED", "true")
        assert client.get(evidence_path + "/owner/destinations").status_code == 403
        actor["id"] = 14
        client.headers['X-Payment-Operator']='14'
        assert client.get(drawer_path).status_code == 403
        assert client.get(evidence_path + "/own").json() == []
        actor["id"] = 12
        client.headers['X-Payment-Operator']='12'
        assert client.get(drawer_path).status_code == 403
        assert client.get(evidence_path + "/owner").json() == []
    assert before == (db.query(MoneyTransaction).count(), db.query(Record).count(), db.query(JournalEntry).count(),
                      db.query(AccountTransfer).count(), db.query(CashReconciliation).count())


def labeled_accounts(context,monkeypatch):
    import json
    db,_=context
    db.add_all([FinancialAccount(id=503,code='TEST-GCASH-2',name='Private fictional wallet 2',account_type='ewallet',subtype='gcash',currency='PHP',is_active=True,requires_physical_count=False,current_balance=99999),
        FinancialAccount(id=504,code='TEST-METRO',name='Private fictional bank 3',account_type='bank',currency='PHP',is_active=True,requires_physical_count=False),
        FinancialAccount(id=505,code='TEST-PNB',name='Private fictional bank 4',account_type='bank',currency='PHP',is_active=True,requires_physical_count=False)])
    db.commit()
    ids={'501':'TEST-GCASH','502':'TEST-BANK','503':'TEST-GCASH-2','504':'TEST-METRO','505':'TEST-PNB'}
    aliases={key:{'id':uid,'code':ids[str(uid)]} for key,uid in {'owner_gcash':501,'dad_gcash':503,'owner_bpi':502,'metrobank':504,'pnb':505}.items()}
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON',json.dumps(ids))
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_REPORTED_DESTINATIONS_JSON',json.dumps(aliases))
    return aliases


def test_staff_friendly_label_only_and_owner_correction(context,monkeypatch):
    db,_=context
    labeled_accounts(context,monkeypatch)
    result=svc.staff_destinations(db,11)
    assert result['required'] is True
    assert {item['label'] for item in result['destinations']}=={'Owner GCash',"Dad's GCash",'Owner BPI','Metrobank','PNB'}
    assert all(set(item)=={'key','label','method'} for item in result['destinations'])
    reject(403,lambda:svc.staff_destinations(db,12))
    reject(422,lambda:svc.submit_observation(db,11,payload()))
    reject(422,lambda:svc.submit_observation(db,11,payload(reported_destination_key='metrobank')))
    p=payload(reported_destination_key='dad_gcash')
    first=svc.submit_observation(db,11,p)
    assert first['reported_destination_label']=="Dad's GCash"
    assert 'reported_destination_account_id' not in first and 'reported_destination_account_code' not in first
    assert svc.submit_observation(db,11,p)==first
    reject(409,lambda:svc.submit_observation(db,11,p.model_copy(update={'reported_destination_key':'owner_gcash'})))
    private=svc.owner_detail(db,12,first['id'])
    assert private['reported_destination_account_id']==503 and private['reported_destination_account_code']=='TEST-GCASH-2'
    reject(409,lambda:svc.review_observation(db,12,first['id'],decision()))
    assert db.query(MoneyTransaction).count()==0
    confirmed=svc.review_observation(db,12,first['id'],decision(destination_correction_acknowledged=True))
    assert confirmed['status']=='received_pending_posting' and confirmed['receiving_account_id']==501
    assert confirmed['reported_destination_account_id']==503 and "Dad's GCash"==confirmed['reported_destination_label']
    assert 'independently corrected' in svc.owner_detail(db,12,first['id'])['review_history'][0]['reason']
    assert db.query(MoneyTransaction).count()==0 and db.get(FinancialAccount,501).current_balance==99999


def test_label_mapping_ambiguous_or_drift_fails_closed(context,monkeypatch):
    import json
    aliases=labeled_accounts(context,monkeypatch)
    aliases['dad_gcash']=aliases['owner_gcash']
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_REPORTED_DESTINATIONS_JSON',json.dumps(aliases))
    db,_=context
    reject(503,lambda:svc.staff_destinations(db,11))
    reject(503,lambda:svc.submit_observation(db,11,payload(reported_destination_key='owner_gcash')))
    assert db.query(Observation).count()==0
