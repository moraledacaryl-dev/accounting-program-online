from datetime import date,datetime
from decimal import Decimal
import base64,json
from fastapi.testclient import TestClient

from test_pool_cash_certification import ctx,fixture_window,ph,P as CASH
from app.api.deps import get_current_user
from app.db.database import get_db
from app.main import app
from app.models.entities import FinancialAccount,ExternalEmployeeReference,TaxonomyNode,MoneyTransaction
from app.models.pool_complete_day import PoolCompleteDayEvidence
from app.services import pool_complete_day as complete,reception_payment_observation as payment

E='/api/reception-payment-observations'
C='/api/pool-complete-day/owner'
def rh(id):return {'X-Pool-Register-Operator':str(id)}
def eh(id):return {'X-Payment-Operator':str(id)}

def test_complete_register_private_projection_and_late_reversal_hold(ctx,monkeypatch):
    db,c,state,_=ctx
    tx,payload,closing=fixture_window(ctx,monkeypatch)
    day=payload['business_date']
    assert c.post(CASH+'/receipt/'+str(tx.id),headers=ph(1),json=payload).status_code==200
    cash_close=c.post(CASH+'/close',headers=ph(1),json=closing);assert cash_close.status_code==200,cash_close.text
    db.add(FinancialAccount(id=99,code='FICT-RECEPTION',name='Fictional Reception Drawer',account_type='cash_drawer',currency='PHP',
       is_active=True,requires_daily_reconciliation=True,requires_physical_count=True))
    for ident,code,kind in [(501,'FICT-OWN-GC','gcash'),(502,'FICT-DAD-GC','gcash'),(503,'FICT-BPI','bank'),(504,'FICT-METRO','bank'),(505,'FICT-PNB','bank')]:
        db.add(FinancialAccount(id=ident,code=code,name=code,account_type='ewallet' if kind=='gcash' else 'bank',
           subtype='gcash' if kind=='gcash' else None,currency='PHP',is_active=True,requires_physical_count=False))
    db.add(TaxonomyNode(id=441,module_slug='other_income',module_name='Other Income',category='Fictional Pool Online',bucket='Admissions',item='Pool Online',is_active=True))
    ref=db.query(ExternalEmployeeReference).filter_by(source_staff_id='101').one();ref.display_name='Fictional Reception'
    db.commit()
    settings={'ACCOUNTING_RECEPTION_DAILY_SCOPE_ENABLED':'true','ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID':'99',
       'ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE':'FICT-RECEPTION','ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON':'{"11":"101"}',
       'ACCOUNTING_RECEPTION_DAILY_REVIEWER_IDS_JSON':'["1"]','ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED':'true',
       'ACCOUNTING_RECEPTION_POOL_PAYMENT_ENABLED':'true','ACCOUNTING_POOL_COMPLETE_DAY_ENABLED':'true',
       'ACCOUNTING_POOL_COMPLETE_SOURCE_POLICY_JSON':json.dumps({'revision':'fixture-complete-1','scope':'hidden_oasis_pool',
            'receipt_sources':['daily_cash_staff','reception_payment_observations'],'tenders':['cash','gcash','bank_transfer']}),
       'ACCOUNTING_POOL_ONLINE_SOURCE_JSON':json.dumps({'taxonomy_id':441,'module':'other_income','category':'Fictional Pool Online','bucket':'Admissions','item':'Pool Online','sources':[None]}),
       'ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON':json.dumps({str(i):k for i,k in [(501,'FICT-OWN-GC'),(502,'FICT-DAD-GC'),(503,'FICT-BPI'),(504,'FICT-METRO'),(505,'FICT-PNB')]}),
       'ACCOUNTING_RECEPTION_PAYMENT_REPORTED_DESTINATIONS_JSON':json.dumps({k:{'id':i,'code':code} for k,i,code in [
          ('owner_gcash',501,'FICT-OWN-GC'),('dad_gcash',502,'FICT-DAD-GC'),('owner_bpi',503,'FICT-BPI'),('metrobank',504,'FICT-METRO'),('pnb',505,'FICT-PNB')]})}
    for k,v in settings.items():monkeypatch.setenv(k,v)
    monkeypatch.setattr(payment,'scan_quarantined_file',lambda _p:None)
    monkeypatch.setattr(complete,'scan_quarantined_file',lambda _p:None)
    # Cash fixture clock is deliberately after the reviewed operating window.
    monkeypatch.setattr(complete,'now',complete.cash.now)
    online_tx=MoneyTransaction(direction='in',financial_account_id=501,amount=250.25,module='other_income',
         category='Fictional Pool Online',subcategory='Admissions',level3_item='Pool Online',transaction_date=day,
         payment_method='gcash',reference_no='FICT-GCASH-CLOSE-1',status='posted',posted_at=day)
    db.add(online_tx);db.commit()
    state['id']=11
    p={'request_key':'eeeeeeee-0000-4000-8000-000000000001','payment_date':day,'method':'gcash','amount':'250.25',
       'issuer_receipt_no':'FICT-ONLINE-RECEIPT','online_reference':'FICT-GCASH-CLOSE-1','reported_destination_key':'owner_gcash',
       'payment_purpose':'pool','pool_adults':1,'pool_children':1,'pool_service_date':day}
    submitted=c.post(E+'/submit',headers=eh(11),json=p);assert submitted.status_code==200,submitted.text
    assert c.get(C+'/'+day,headers=rh(11)).status_code==403
    state['id']=1
    review={'expected_revision':1,'action':'link_existing','reason':'Independent fictional exact credit and admission checked',
       'credit_date':day,'credit_amount':'250.25','credit_reference':'FICT-GCASH-CLOSE-1','receiving_account_id':501,
       'existing_transaction_id':online_tx.id,'pool_verified_adults':1,'pool_verified_children':1,
       'pool_original_receipt_no':'FICT-ONLINE-RECEIPT','pool_first_entry_at':payload['first_entry_at'],
       'pool_receipt_photo_mime':'image/png','pool_receipt_photo_base64':base64.b64encode(b'\x89PNG\r\n\x1a\nfictional-online-close-receipt').decode()}
    reviewed=c.post(E+'/owner/'+str(submitted.json()['id'])+'/review',headers=eh(1),json=review);assert reviewed.status_code==200,reviewed.text
    status=c.get(C+'/'+day,headers=rh(1));assert status.status_code==200,status.text
    assert status.json()['complete'] is False and len(status.json()['candidate']['members'])==2,status.text
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setenv('ACCOUNTING_POOL_COMPLETE_EXPORT_ENABLED','true')
    receipt_key = 'Fict-ReceiptKey-Kd69BZ5rVLq7HwAT38'
    parent_key = 'Fict-ParentKey-h2z8qC6E1xP4Nv9L3f'
    monkeypatch.setenv('ACCOUNTING_POOL_RECEIPTS_KEY', receipt_key)
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_PAYMENTS_KEY', parent_key)
    private = TestClient(app, client=('127.0.0.1', 12345))
    parent_path = '/api/integrations/reception/parent-pool-payments'
    parent_headers = {'X-Parent-Pool-Payments-Key': parent_key}
    path='/api/integrations/reception/pool-receipts/'+day
    headers={'X-Pool-Receipts-Key':receipt_key}

    assert private.get(parent_path, headers=parent_headers).status_code == 404
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_PAYMENTS_ENABLED', 'true')
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_PROPERTY_ID', '253718')
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_MAPPING_REVISION', 'a' * 64)
    assert private.get(parent_path).status_code == 401
    assert private.get(parent_path, headers={'X-Parent-Pool-Payments-Key': receipt_key}).status_code == 401
    assert private.get(parent_path, headers={**parent_headers, 'X-Forwarded-For': '127.0.0.1'}).status_code == 404
    public = TestClient(app, client=('192.0.2.1', 12345))
    assert public.get(parent_path, headers=parent_headers).status_code == 404
    assert private.get(parent_path, headers=parent_headers).status_code == 503
    assert private.get(path).status_code==401
    assert private.get(path,headers={**headers,'Forwarded':'fixture'}).status_code==404
    assert private.get(path,headers=headers).status_code==503
    totals={'cash':{'receipt_count':1,'adults':3,'children':0,'centavos':45000},
            'gcash':{'receipt_count':1,'adults':1,'children':1,'centavos':25025},
            'bank_transfer':{'receipt_count':0,'adults':0,'children':0,'centavos':0}}
    close={'business_date':day,'selected_transaction_ids':[tx.id,online_tx.id],'totals':totals,
           'no_adjustments':True,'registry_note':'Complete original fictional register inspected including both exact receipts',
           'register_mime':'application/pdf','register_base64':base64.b64encode(b'%PDF-1.4\nfictional-complete-register').decode(),
           'request_key':'eeeeeeee-0000-4000-8000-000000000002'}
    assert c.post(C+'/certify',headers=rh(1),json={**close,'selected_transaction_ids':[tx.id]}).status_code==409
    wrong={**totals,'gcash':{**totals['gcash'],'centavos':25000}}
    assert c.post(C+'/certify',headers=rh(1),json={**close,'totals':wrong}).status_code==409
    saved=c.post(C+'/certify',headers=rh(1),json=close);assert saved.status_code==200,saved.text
    assert c.post(C+'/certify',headers=rh(1),json=close).json()['id']==saved.json()['id']
    result=private.get(path,headers=headers);assert result.status_code==200,result.text
    obj=result.json();assert obj['complete'] is True and len(obj['receipts'])==2
    assert sum(x['cash_received'] for x in obj['receipts'])==45000 and sum(x['online_received'] for x in obj['receipts'])==25025
    assert 'FICT-ONLINE-RECEIPT' not in result.text and 'FICT-GCASH' not in result.text
    assert len(db.query(PoolCompleteDayEvidence).all())==1 and db.query(MoneyTransaction).count()==2
    assert private.get(parent_path, headers=parent_headers).status_code == 503  # Wrong mapping pin.
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_MAPPING_REVISION', complete.verified(db, date.fromisoformat(day))['mapping_revision'])
    result = private.get(parent_path, headers=parent_headers)
    assert result.status_code == 200, result.text
    assert result.headers['cache-control'] == 'private, no-store'
    assert result.json() == {
        'property_id': '253718', 'business_date': day,
        'observed_at': complete.now().isoformat(), 'coverage': 'complete_pool_receipt_evidence',
        'currency': 'PHP', 'cash': {'centavos': 45000, 'adults': 3, 'children': 0},
        'gcash': {'centavos': 25025, 'adults': 1, 'children': 1},
    }
    assert len(db.query(PoolCompleteDayEvidence).all()) == 1 and db.query(MoneyTransaction).count() == 2
    with monkeypatch.context() as isolated:
        isolated.setenv('ACCOUNTING_PARENT_POOL_PAYMENTS_KEY', receipt_key)
        assert private.get(parent_path, headers={'X-Parent-Pool-Payments-Key': receipt_key}).status_code == 503
        # Reciprocal: the aggregate credential must also disable the receipt-level path.
        assert private.get(path, headers=headers).status_code == 503
    online_tx.is_reversed=True;db.commit()
    assert private.get(parent_path, headers=parent_headers).status_code == 503
    assert private.get(path,headers=headers).status_code==503
    assert c.get(C+'/'+day,headers=rh(1)).json()['complete'] is False
