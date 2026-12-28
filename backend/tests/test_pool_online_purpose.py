from datetime import date,datetime
from decimal import Decimal
import base64,json
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from test_reception_payment_observation import context,labeled_accounts,payload,decision
from app.api import reception_payment_observations as api
from app.api.deps import get_current_user
from app.db.database import get_db
from app.models.entities import MoneyTransaction,TaxonomyNode,FinancialAccount
from app.models.reception_payment import ReceptionPaymentObservation
from app.models.pool_online_proof import PoolOnlineFirstEntryEvidence
from app.services import reception_payment_observation as svc

P='/reception-payment-observations'
DAY='2026-12-26'


def setup(context,monkeypatch):
    db,_=context
    labeled_accounts(context,monkeypatch)
    db.add(TaxonomyNode(id=441,module_slug='other_income',module_name='Other Income',category='Fictional Pool',bucket='Admissions',item='Pool Online',is_active=True))
    db.commit()
    monkeypatch.setenv('ACCOUNTING_RECEPTION_POOL_PAYMENT_ENABLED','true')
    monkeypatch.setenv('ACCOUNTING_POOL_CASH_WINDOW_JSON',json.dumps({'key':'pool','start':'08:00','end':'20:00','mapping_revision':'fiction-1'}))
    monkeypatch.setenv('ACCOUNTING_POOL_ONLINE_SOURCE_JSON',json.dumps({'taxonomy_id':441,'module':'other_income','category':'Fictional Pool','bucket':'Admissions','item':'Pool Online','sources':[None]}))
    app=FastAPI();app.include_router(api.router,prefix=P);actor={'id':11}
    app.dependency_overrides[get_current_user]=lambda:SimpleNamespace(id=actor['id'])
    app.dependency_overrides[get_db]=lambda:db
    return app,actor


def data(**changes):
    return payload(booking_reference=None,folio_reference=None,reported_destination_key='owner_gcash',
                   payment_purpose='pool',pool_adults=3,pool_children=2,pool_service_date=date.fromisoformat(DAY),
                   **changes).model_dump(mode='json')


def review(**changes):
    fields={'pool_verified_adults':3,'pool_verified_children':2,'pool_original_receipt_no':'R-TEST-01',
            'pool_first_entry_at':datetime.fromisoformat(DAY+'T10:00:00+08:00'),'pool_receipt_photo_mime':'image/png',
            'pool_receipt_photo_base64':base64.b64encode(b'\x89PNG\r\n\x1a\nfictional-original-pool-receipt').decode()}
    return decision(**{**fields,**changes}).model_dump(mode='json')


def test_reported_and_credit_confirmed_pool_are_not_verified_without_canonical_record(context,monkeypatch):
    db,_=context
    # Historical generic evidence remains unclassified; no migration backfill.
    legacy=svc.submit_observation(db,11,payload(issuer_receipt_no='LEGACY',online_reference='LEGACY-REF'))
    app,actor=setup(context,monkeypatch)
    with TestClient(app) as c:
        c.headers['X-Payment-Operator']='11'
        scope=c.get(P+'/destinations').json()
        assert scope['pool_purpose_enabled'] is True and len(scope['destinations'])==5
        p=data()
        assert c.post(P+'/submit',json={**p,'payment_purpose':None}).status_code==422
        assert c.post(P+'/submit',json={**p,'pool_children':None}).status_code==422
        response=c.post(P+'/submit',json=p)
        assert response.status_code==200,response.text
        rid=response.json()['id'];assert response.json()['pool_adults']==3
        assert c.post(P+'/submit',json=p).json()['id']==rid
        assert c.post(P+'/submit',json={**p,'pool_adults':4}).status_code==409
        assert c.get(P+'/owner/pool-report/'+DAY).status_code==403
        actor['id']=12;c.headers['X-Payment-Operator']='12'
        report=c.get(P+'/owner/pool-report/'+DAY).json()
        assert report['unclassified_legacy_observations']==1 and report['methods']['gcash']['reported_adults']==3
        assert report['methods']['gcash']['verified_centavos'] is None
        assert c.post(P+'/owner/'+str(rid)+'/review',json=review(pool_verified_children=1)).status_code==422
        assert c.post(P+'/owner/'+str(rid)+'/review',json=decision().model_dump(mode='json')).status_code==422
        saved=c.post(P+'/owner/'+str(rid)+'/review',json=review())
        assert saved.status_code==200,saved.text
        assert c.get(P+'/owner/'+str(rid)).json()['pool_evidence_status']=='received_pending_canonical'
        report=c.get(P+'/owner/pool-report/'+DAY).json()
        assert not report['complete'] and report['methods']['gcash']['held_receipts']==1 and report['methods']['gcash']['verified_centavos'] is None
        assert db.get(ReceptionPaymentObservation,legacy['id']).payment_purpose is None
        assert len(db.execute(select(PoolOnlineFirstEntryEvidence)).scalars().all())==1
        assert not db.execute(select(MoneyTransaction)).scalars().all()
        assert db.get(FinancialAccount,501).current_balance==99999


def test_exact_link_requires_explicit_pool_taxonomy_and_unique_credit(context,monkeypatch):
    db,_=context;app,actor=setup(context,monkeypatch)
    tx=MoneyTransaction(direction='in',financial_account_id=501,amount=250.25,module='rooms',
        transaction_date=DAY,payment_method='gcash',reference_no='G-TEST-01',status='posted',posted_at=DAY)
    db.add(tx);db.commit()
    with TestClient(app) as c:
        c.headers['X-Payment-Operator']='11';r=c.post(P+'/submit',json=data());assert r.status_code==200,r.text
        rid=r.json()['id'];actor['id']=12;c.headers['X-Payment-Operator']='12'
        p=review(action='link_existing',existing_transaction_id=tx.id)
        assert c.post(P+'/owner/'+str(rid)+'/review',json=p).status_code==409
        tx.module='other_income';tx.category='Fictional Pool';tx.subcategory='Admissions';tx.level3_item='Pool Online';db.commit()
        duplicate=MoneyTransaction(direction='in',financial_account_id=501,amount=250.25,module='other_income',category='Fictional Pool',
            subcategory='Admissions',level3_item='Pool Online',transaction_date=DAY,payment_method='gcash',reference_no='G TEST 01',status='posted',posted_at=DAY)
        db.add(duplicate);db.commit()
        assert c.post(P+'/owner/'+str(rid)+'/review',json=p).status_code==409
        db.delete(duplicate);db.commit()
        linked=c.post(P+'/owner/'+str(rid)+'/review',json=p);assert linked.status_code==200,linked.text
        assert c.get(P+'/owner/'+str(rid)).json()['pool_evidence_status']=='verified_linked'
        report=c.get(P+'/owner/pool-report/'+DAY).json()
        assert report['methods']['gcash']['verified_adults']==3 and report['methods']['gcash']['verified_children']==2
        assert report['methods']['gcash']['verified_centavos']==25025 and report['complete'] is False
        assert db.query(MoneyTransaction).count()==1
        # A conflicting receipt photo appearing in the CASH proof store later
        # cannot be counted twice. Fictional conflicting persisted evidence.
        from app.models.pool_cash_certification import PoolFirstEntryEvidence
        online_proof=db.query(PoolOnlineFirstEntryEvidence).one()
        conflict=PoolFirstEntryEvidence(transaction_id=tx.id,owner_id=12,account_id=501,business_date=DAY,
            window_key=DAY+':pool',request_key='bbbbbbbb-0000-4000-8000-000000000001',content_hash='a'*64,
            source_hash='b'*64,evidence_json='{}',photo_mime='image/png',photo_sha256=online_proof.photo_sha256,
            photo_bytes=online_proof.photo_bytes,verified_at=online_proof.verified_at)
        db.add(conflict);db.commit()
        assert c.get(P+'/owner/pool-report/'+DAY).json()['methods']['gcash']['verified_centavos'] is None
        db.delete(conflict);db.commit()
        assert c.get(P+'/owner/pool-report/'+DAY).json()['methods']['gcash']['verified_centavos']==25025
        tx.is_reversed=True;db.commit()
        assert c.get(P+'/owner/pool-report/'+DAY).json()['methods']['gcash']['verified_centavos'] is None
        assert c.get(P+'/owner/'+str(rid)).json()['pool_evidence_status']=='held'
