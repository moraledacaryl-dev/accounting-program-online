from test_pool_online_purpose import context,setup,data,review,P,DAY
from fastapi.testclient import TestClient
from app.models.entities import MoneyTransaction,FinancialAccount
from app.models.pool_online_proof import PoolOnlineFirstEntryEvidence
from app.models.pool_online_canonical_link import PoolOnlineCanonicalLink
from app.models.reception_payment import ReceptionPaymentDecision

def test_later_owner_link_does_not_modify_original_proof_or_post_again(context,monkeypatch):
    db,_=context;app,actor=setup(context,monkeypatch)
    with TestClient(app) as c:
        c.headers['X-Payment-Operator']='11'
        r=c.post(P+'/submit',json=data());assert r.status_code==200,r.text
        rid=r.json()['id'];actor['id']=12;c.headers['X-Payment-Operator']='12'
        confirmed=c.post(P+'/owner/'+str(rid)+'/review',json=review());assert confirmed.status_code==200,confirmed.text
        original=db.query(PoolOnlineFirstEntryEvidence).one()
        original_snapshot=(original.id,original.evidence_json,original.evidence_hash,original.canonical_transaction_id,original.review_revision,original.verified_at)
        tx=MoneyTransaction(direction='in',financial_account_id=501,amount=250.25,module='rooms',
            transaction_date=DAY,payment_method='gcash',reference_no='G-TEST-01',status='posted',posted_at=DAY)
        db.add(tx);db.commit()
        path=P+'/owner/'+str(rid)+'/pool-link-canonical'
        link={'request_key':'dddddddd-0000-4000-8000-000000000001','expected_revision':2,
              'existing_transaction_id':tx.id,'reason':'Independently located exact posted fictional Pool credit'}
        assert c.post(path,json=link).status_code==404
        monkeypatch.setenv('ACCOUNTING_POOL_ONLINE_LATER_LINK_ENABLED','true')
        assert c.get(P+'/owner/'+str(rid)).json()['pool_later_link_available'] is True
        actor['id']=11;c.headers['X-Payment-Operator']='11';assert c.post(path,json=link).status_code==403
        actor['id']=12;c.headers['X-Payment-Operator']='12'
        assert c.post(path,json=link).status_code==409
        tx.module='other_income';tx.category='Fictional Pool';tx.subcategory='Admissions';tx.level3_item='Pool Online';db.commit()
        assert c.post(path,json={**link,'expected_revision':1}).status_code==409
        result=c.post(path,json=link);assert result.status_code==200,result.text
        assert result.json()['status']=='linked_existing' and result.json()['revision']==3 and result.json()['pool_evidence_status']=='verified_linked'
        assert c.post(path,json=link).json()['revision']==3
        assert c.post(path,json={**link,'reason':'Changed link note'}).status_code==409
        db.refresh(original)
        assert (original.id,original.evidence_json,original.evidence_hash,original.canonical_transaction_id,original.review_revision,original.verified_at)==original_snapshot
        assert db.query(PoolOnlineCanonicalLink).count()==1
        assert [x.action for x in db.query(ReceptionPaymentDecision).order_by(ReceptionPaymentDecision.revision).all()]==['confirm_online_credit','link_pool_canonical']
        report=c.get(P+'/owner/pool-report/'+DAY).json();assert report['methods']['gcash']['verified_centavos']==25025 and report['complete'] is False
        assert db.query(MoneyTransaction).count()==1 and db.get(FinancialAccount,501).current_balance==99999
        tx.is_reversed=True;db.commit()
        assert c.get(P+'/owner/pool-report/'+DAY).json()['methods']['gcash']['verified_centavos'] is None
        assert c.post(path,json=link).status_code==409
