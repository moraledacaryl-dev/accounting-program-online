from datetime import date,datetime,timedelta
from decimal import Decimal
import base64,json
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from test_daily_cash_entry import PATH, entry, h
from test_pool_cash_certification import ctx,fixture_window,ph,P as CASH
from app.api.deps import get_current_user
from app.db.database import get_db
from app.main import app
from app.models.entities import AccountTransfer, SystemSetting
from app.models.entities import FinancialAccount,ExternalEmployeeReference,TaxonomyNode,MoneyTransaction
from app.models.pool_complete_day import PoolCompleteDayEvidence
from app.services import pool_tariff
from app.services import pool_complete_day as complete,reception_payment_observation as payment

E='/api/reception-payment-observations'
C='/api/pool-complete-day/owner'
def rh(id):return {'X-Pool-Register-Operator':str(id)}
def eh(id):return {'X-Payment-Operator':str(id)}

def open_day(ctx,monkeypatch):
    db,c,state,_=ctx
    tx,payload,closing=fixture_window(ctx,monkeypatch)
    day=payload['business_date']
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
    state['id']=11
    p={'request_key':'eeeeeeee-0000-4000-8000-000000000001','payment_date':day,'method':'gcash','amount':'250.25',
       'issuer_receipt_no':'FICT-ONLINE-RECEIPT','online_reference':'FICT-GCASH-CLOSE-1','reported_destination_key':'owner_gcash',
       'payment_purpose':'pool','pool_adults':1,'pool_children':1,'pool_service_date':day}
    return tx,payload,closing,p


def intraday_client(ctx, monkeypatch, day):
    db, _, _, _ = ctx
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    key = 'Fict-ParentKey-h2z8qC6E1xP4Nv9L3f'
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_PAYMENTS_KEY', key)
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_PAYMENTS_ENABLED', 'true')
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_PROPERTY_ID', '253718')
    scope = complete.complete_scope(db, db.get(complete.User, 1), date.fromisoformat(day))[3]
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_MAPPING_REVISION', complete.configuration_revision(scope))
    private = TestClient(app, client=('127.0.0.1', 12345))
    return lambda: private.get('/api/integrations/reception/parent-pool-payments',
                               headers={'X-Parent-Pool-Payments-Key': key})


def test_intraday_reports_are_optional_distinct_and_reviewed(ctx, monkeypatch):
    db, c, state, _ = ctx
    tx, payload, closing, p = open_day(ctx, monkeypatch)
    day = payload['business_date']
    read = intraday_client(ctx, monkeypatch, day)
    assert read().status_code == 503
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED', 'true')
    first = read().json()
    assert first['coverage'] == 'reported_pool_receipts'
    cash = dict(receipt_count=1, centavos=45000, adults=3, children=0)
    assert first['cash'] == dict(submitted=cash, verified=None)
    assert first['gcash'] == dict(submitted=None, verified=None)
    for _ in range(2):
        assert c.post(E+'/submit', headers=eh(11), json=p).status_code == 200
    report = read()
    assert report.json()['gcash'] == dict(submitted=dict(receipt_count=1, centavos=25025, adults=1, children=1), verified=None)
    assert 'FICT' not in report.text and 'owner' not in report.text and 'account' not in report.text
    assert report.headers['cache-control'] == 'private, no-store'
    extra = c.post(PATH+'/submit', headers=h(11), json=entry(receipt_no='FICT-REC-2'))
    assert extra.status_code == 200, extra.text
    assert read().json()['cash']['submitted']['centavos'] == 90000
    state['id'] = 1
    rejected = c.post(PATH+'/owner/'+str(extra.json()['id'])+'/review', headers=h(1),
                      json={'decision':'reject', 'reason':'Fictional void before posting'})
    assert rejected.status_code == 200, rejected.text
    assert c.post(CASH+'/receipt/'+str(tx.id), headers=ph(1), json=payload).status_code == 200
    assert read().json()['cash'] == dict(submitted=cash, verified=cash)
    assert db.query(PoolCompleteDayEvidence).count() == 0
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_MAPPING_REVISION', 'a'*64)
    assert read().status_code == 503


def test_complete_register_private_projection_and_late_reversal_hold(ctx,monkeypatch):
    db,c,state,_=ctx
    tx,payload,closing,p=open_day(ctx,monkeypatch)
    day=payload['business_date']
    state['id']=1
    assert c.post(CASH+'/receipt/'+str(tx.id),headers=ph(1),json=payload).status_code==200
    cash_close=c.post(CASH+'/close',headers=ph(1),json=closing);assert cash_close.status_code==200,cash_close.text
    online_tx=MoneyTransaction(direction='in',financial_account_id=501,amount=250.25,module='other_income',
         category='Fictional Pool Online',subcategory='Admissions',level3_item='Pool Online',transaction_date=day,
         payment_method='gcash',reference_no='FICT-GCASH-CLOSE-1',status='posted',posted_at=day)
    db.add(online_tx);db.commit()
    state['id']=11
    submitted=c.post(E+'/submit',headers=eh(11),json=p);assert submitted.status_code==200,submitted.text
    assert c.get(C+'/'+day,headers=rh(11)).status_code==403
    read = intraday_client(ctx, monkeypatch, day)
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED','true')
    assert read().status_code == 503  # Candidate duplicate, awaiting independent linkage.
    state['id']=1
    review={'expected_revision':1,'action':'link_existing','reason':'Independent fictional exact credit and admission checked',
       'credit_date':day,'credit_amount':'250.25','credit_reference':'FICT-GCASH-CLOSE-1','receiving_account_id':501,
       'existing_transaction_id':online_tx.id,'pool_verified_adults':1,'pool_verified_children':1,
       'pool_original_receipt_no':'FICT-ONLINE-RECEIPT','pool_first_entry_at':payload['first_entry_at'],
       'pool_receipt_photo_mime':'image/png','pool_receipt_photo_base64':base64.b64encode(b'\x89PNG\r\n\x1a\nfictional-online-close-receipt').decode()}
    reviewed=c.post(E+'/owner/'+str(submitted.json()['id'])+'/review',headers=eh(1),json=review);assert reviewed.status_code==200,reviewed.text
    assert read().json()['gcash']['verified'] == dict(receipt_count=1, centavos=25025, adults=1, children=1)
    monkeypatch.delenv('ACCOUNTING_PARENT_POOL_PAYMENTS_ENABLED')
    monkeypatch.delenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED')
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
    read = intraday_client(ctx, monkeypatch, day)
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED','true')
    assert read().json() == result.json()
    assert obj['mapping_revision'] == complete.verified(db, date.fromisoformat(day))['mapping_revision']
    monkeypatch.setenv('ACCOUNTING_POOL_RECEIPTS_STABLE_MAPPING_ENABLED', 'true')
    stable = private.get(path,headers=headers).json()
    assert stable['mapping_revision'] == complete.configuration_revision(complete.verified(db, date.fromisoformat(day))['scope'])
    assert stable['mapping_revision'] != obj['mapping_revision']
    assert stable['receipts'] == obj['receipts'] and stable['window_key'] == obj['window_key']
    with db.begin_nested() as savepoint:
        add_settlement(db, day, tx.reference_no.replace('-', ' '))
        assert read().status_code == 503
        assert private.get(path, headers=headers).status_code == 503
        savepoint.rollback()
    assert read().status_code == 200
    # A late linked correction with a different reference and taxonomy may be
    # imported before the original reversal flag is set. Both exact source
    # receipts must be held, despite still looking individually unreversed.
    later=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
    for original in (tx,online_tx):
        with db.begin_nested() as savepoint:
            db.add(MoneyTransaction(direction='out',financial_account_id=original.financial_account_id,
                amount=original.amount,module='adjustment',category='Fictional Correction',
                transaction_date=later,payment_method=original.payment_method,reference_no='FICT-LATE-CORRECTION',
                status='posted',posted_at=later,reversed_from_id=original.id))
            db.flush()
            assert original.is_reversed is False
            assert read().status_code == 503
            assert private.get(path,headers=headers).status_code == 503
            status=c.get(C+'/'+day,headers=rh(1)).json()
            assert status['candidate'] is None and status['complete'] is False
            savepoint.rollback()
        assert read().status_code == 200
        assert private.get(path,headers=headers).status_code == 200
    # An unrelated reversal, including on the same online receiving account,
    # is not a Pool correction and must not invalidate the certified day.
    with db.begin_nested() as savepoint:
        unrelated=MoneyTransaction(direction='in',financial_account_id=501,amount=10,module='other_income',
            category='Fictional Unrelated',transaction_date=later,payment_method='gcash',reference_no='FICT-OTHER-LATER',
            status='posted',posted_at=later)
        db.add(unrelated);db.flush()
        db.add(MoneyTransaction(direction='out',financial_account_id=501,amount=10,module='adjustment',
            category='Fictional Correction',transaction_date=later,payment_method='gcash',reference_no='FICT-OTHER-REVERSAL',
            status='posted',posted_at=later,reversed_from_id=unrelated.id))
        db.flush()
        assert read().status_code == 200
        assert private.get(path,headers=headers).status_code == 200
        savepoint.rollback()
    assert db.query(MoneyTransaction).count()==2
    online_tx.is_reversed=True;db.commit()
    assert private.get(parent_path, headers=parent_headers).status_code == 503
    assert private.get(path,headers=headers).status_code==503
    assert c.get(C+'/'+day,headers=rh(1)).json()['complete'] is False



def test_complete_register_rechecks_original_other_payment_before_exclusion(ctx, monkeypatch):
    db, c, state, _ = ctx
    cash_tx, payload, closing, report = open_day(ctx, monkeypatch)
    day = payload['business_date']
    state['id'] = 1
    assert c.post(CASH+'/receipt/'+str(cash_tx.id), headers=ph(1), json=payload).status_code == 200
    assert c.post(CASH+'/close', headers=ph(1), json=closing).status_code == 200
    db.add(TaxonomyNode(id=442,module_slug='other_income',module_name='Other Income',
                        category='Fictional Room Payment',bucket='Lodging',item='Room',is_active=True))
    other_tx = MoneyTransaction(direction='in',financial_account_id=501,amount=250.25,module='other_income',
        category='Fictional Room Payment',subcategory='Lodging',level3_item='Room',transaction_date=day,
        payment_method='gcash',reference_no='FICT-GCASH-CLOSE-1',status='posted',posted_at=day)
    db.add(other_tx); db.commit()
    state['id'] = 11
    other_report = {k:v for k,v in report.items() if k not in ('pool_adults','pool_children','pool_service_date')}
    other_report['payment_purpose'] = 'other'
    posted = c.post(E+'/submit',headers=eh(11),json=other_report)
    assert posted.status_code == 200, posted.text
    state['id'] = 1
    linked = c.post(E+'/owner/'+str(posted.json()['id'])+'/review',headers=eh(1),json={
        'expected_revision':1,'action':'link_existing','reason':'Independent fictional non-Pool credit checked',
        'credit_date':day,'credit_amount':'250.25','credit_reference':'FICT-GCASH-CLOSE-1',
        'receiving_account_id':501,'existing_transaction_id':other_tx.id})
    assert linked.status_code == 200, linked.text
    totals = {'cash':dict(receipt_count=1,adults=3,children=0,centavos=45000),
              **{method:dict(receipt_count=0,adults=0,children=0,centavos=0)
                 for method in ('gcash','bank_transfer')}}
    candidate = c.get(C+'/'+day,headers=rh(1)).json()
    assert candidate['candidate']['totals'] == totals
    assert [item['transaction_id'] for item in candidate['candidate']['members']] == [cash_tx.id]
    certificate = {'business_date':day,'selected_transaction_ids':[cash_tx.id],'totals':totals,
        'no_adjustments':True,'registry_note':'Complete fictional register and the excluded original reviewed',
        'register_mime':'application/pdf','register_base64':base64.b64encode(b'%PDF-1.4\nfictional-other-register').decode(),
        'request_key':'eeeeeeee-0000-4000-8000-000000000009'}
    saved = c.post(C+'/certify',headers=rh(1),json=certificate)
    assert saved.status_code == 200, saved.text

    monkeypatch.setitem(app.dependency_overrides,get_db,lambda:db)
    monkeypatch.setenv('ACCOUNTING_POOL_COMPLETE_EXPORT_ENABLED','true')
    key='Fict-ReceiptKey-Kd69BZ5rVLq7HwAT38'
    monkeypatch.setenv('ACCOUNTING_POOL_RECEIPTS_KEY',key)
    private=TestClient(app,client=('127.0.0.1',12345))
    def read():
        return private.get('/api/integrations/reception/pool-receipts/'+day,headers={'X-Pool-Receipts-Key':key})
    assert read().status_code == 200
    assert len(read().json()['receipts']) == 1

    # A conflicting stored report must invalidate both owner review and export.
    # These are isolated fixture mutations, never an app write or real adjustment.
    row = db.get(complete.Observation,posted.json()['id'])
    for changed in ({'issuer_receipt_no':'FICT-CHANGED-OTHER','normalized_receipt_no':'FICTCHANGEDOTHER'},
                    {'note':'A changed fictional report'},{'booking_reference':'FICT-CHANGED-BOOKING'}):
        with db.begin_nested() as savepoint:
            for name, value in changed.items():
                setattr(row,name,value)
            db.flush()
            status=c.get(C+'/'+day,headers=rh(1)).json()
            assert status['candidate'] is None and status['complete'] is False
            assert read().status_code == 503
            savepoint.rollback()
        assert read().status_code == 200
    # The actual schema already rejects mixing an Other payment with Pool
    # quantities. Assert that integrity constraint rather than manufacturing a
    # row the database cannot store. The valid metadata mutations above still
    # exercise the original-evidence guard through both HTTP entry points.
    with pytest.raises(IntegrityError, match='ck_reception_pool_purpose'):
        with db.begin_nested():
            row.pool_adults = 1
            db.flush()
    assert read().status_code == 200
    assert db.query(PoolCompleteDayEvidence).count() == 1
    assert db.query(MoneyTransaction).count() == 2


def test_configuration_pin_keeps_exact_window_and_mappings_across_days(ctx, monkeypatch):
    db, _, _, _ = ctx
    _, payload, _, _ = open_day(ctx, monkeypatch)
    today = date.fromisoformat(payload['business_date'])
    owner = db.get(complete.User, 1)
    def scope(day):
        return complete.complete_scope(db, owner, day)[3]
    earlier = date.fromordinal(today.toordinal() - 1)
    pin = complete.configuration_revision(scope(today))
    assert complete.digest(scope(earlier)) != complete.digest(scope(today))
    assert complete.configuration_revision(scope(earlier)) == pin
    other = scope(today)
    other['cash']['account_id'] += 1
    assert complete.configuration_revision(other) != pin
    other = scope(today)
    other['cash']['window'][1] = today.isoformat() + 'T00:01:00+08:00'
    assert complete.configuration_revision(other) != pin
    other = scope(today)
    other['friendly_destinations'][0]['id'] += 1
    assert complete.configuration_revision(other) != pin


@pytest.mark.parametrize("source,target,reversed_entry,days_ago,expected", [
    (21, 22, False, 0, 503),
    (22, 21, False, 0, 503),
    (21, 22, True, 0, 503),
    (21, 22, False, 1, 200),
    (99, 22, False, 0, 200),
])
def test_intraday_transfer_scope(ctx, monkeypatch, source, target, reversed_entry, days_ago, expected):
    db, client, _, _ = ctx
    _, payload, _, receipt = open_day(ctx, monkeypatch)
    day = payload['business_date']
    read = intraday_client(ctx, monkeypatch, day)
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED', 'true')
    receipt['reported_destination_key'] = 'dad_gcash'
    assert client.post(E+'/submit', headers=eh(11), json=receipt).status_code == 200
    before = read().json()
    assert before['cash']['submitted'] and before['gcash']['submitted']
    when = (date.fromisoformat(day) - timedelta(days=days_ago)).isoformat()
    db.add(AccountTransfer(transfer_date=when, transfer_at=when+'T09:10',
        from_account_id=source, to_account_id=target, amount=50, reference_no='FICT-UNRELATED',
        status='posted', posted_at=when, created_by='fictional-owner',
        approved_by='fictional-owner', is_reversed=reversed_entry))
    db.commit()
    result = read()
    assert result.status_code == expected
    assert result.headers['cache-control'] == 'private, no-store'
    assert 'FICT' not in result.text
    if expected == 503:
        assert 'centavos' not in result.text
    else:
        for tender in ('cash', 'gcash'):
            assert result.json()[tender] == before[tender]


@pytest.mark.parametrize("tender,approved", [("cash", False), ("cash", True), ("gcash", False)])
def test_intraday_rechecks_original_rate(ctx, monkeypatch, tender, approved):
    db, client, state, _ = ctx
    _, payload, _, receipt = open_day(ctx, monkeypatch)
    day = payload['business_date']
    read = intraday_client(ctx, monkeypatch, day)
    for flag in ('PARENT_POOL_INTRADAY', 'POOL_TARIFF', 'ONLINE_POOL_TARIFF'):
        monkeypatch.setenv('ACCOUNTING_'+flag+'_ENABLED', 'true')
    revision = pool_tariff.save(db, 21, db.get(complete.User, 1), pool_tariff.Change(
        effective_from=day, adult_centavos=15000, child_centavos=10000, previous_revision=0))['revision']
    if tender == 'cash':
        response = client.post(PATH+'/submit', headers=h(11), json=entry(
            receipt_no='FICT-RATE-2', tariff_revision=revision))
        expected = 90000
    else:
        response = client.post(E+'/submit', headers=eh(11), json=dict(
            receipt, amount='250.00', tariff_revision=revision))
        expected = 25000
    assert response.status_code == 200, response.text
    assert read().json()[tender]['submitted']['centavos'] == expected
    if approved:
        state['id'] = 1
        review = client.post(PATH+'/owner/'+str(response.json()['id'])+'/review', headers=h(1),
            json=dict(decision='approve', receipt_no='FICT-RATE-2', amount='450',
                      reason='Checked fictional original', pool_adults=3, pool_children=0))
        assert review.status_code == 200, review.text
        assert read().json()['cash']['submitted']['centavos'] == expected
    original = db.get(SystemSetting, revision)
    original.value_json = json.dumps(dict(json.loads(original.value_json), adult_centavos=16000))
    db.commit()
    held = read()
    assert held.status_code == 503
    assert 'centavos' not in held.text


def test_intraday_holds_changed_unconfirmed_wallet_report(ctx, monkeypatch):
    db, client, _, _ = ctx
    _, payload, _, receipt = open_day(ctx, monkeypatch)
    read = intraday_client(ctx, monkeypatch, payload['business_date'])
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED', 'true')
    assert client.post(E+'/submit', headers=eh(11), json=receipt).status_code == 200
    assert read().json()['gcash']['submitted']['centavos'] == 25025
    db.query(complete.Observation).one().amount = Decimal('750.25')
    db.commit()
    assert read().status_code == 503


def test_intraday_adjustments_and_stale_credit_hold(ctx, monkeypatch):
    db, c, _, _ = ctx
    tx, payload, _, p = open_day(ctx, monkeypatch)
    read = intraday_client(ctx, monkeypatch, payload['business_date'])
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED', 'true')
    assert c.post(E+'/submit', headers=eh(11), json=p).status_code == 200
    assert read().status_code == 200
    row = db.query(complete.Observation).one()
    row.pool_mapping_revision = 'stale'
    db.commit()
    assert read().status_code == 503
    row.pool_mapping_revision = 'fixture-v1'
    db.commit()
    assert read().status_code == 200
    refund = MoneyTransaction(direction='out',financial_account_id=501,amount=250.25,module='other_income',
        category='Fictional Pool Online',subcategory='Admissions',level3_item='Pool Online',
        transaction_date=payload['business_date'],payment_method='gcash',reference_no='FICT-REFUND',
        status='posted',posted_at=payload['business_date'])
    db.add(refund)
    db.commit()
    assert read().status_code == 503


def test_credit_remains_pending_until_independent_canonical_link(ctx, monkeypatch):
    db, c, state, _ = ctx
    _, payload, _, payment_report = open_day(ctx, monkeypatch)
    day = payload['business_date']
    read = intraday_client(ctx, monkeypatch, day)
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED', 'true')
    monkeypatch.setenv('ACCOUNTING_POOL_ONLINE_LATER_LINK_ENABLED', 'true')
    submitted = c.post(E+'/submit', headers=eh(11), json=payment_report)
    path = E+'/owner/'+str(submitted.json()['id'])
    state['id'] = 1
    proof = dict(expected_revision=1, action='confirm_online_credit',
                 reason='Independent fictional receipt and credit verified',
                 credit_date=day, credit_amount='250.25', credit_reference='FICT-GCASH-CLOSE-1',
                 receiving_account_id=501, pool_verified_adults=1, pool_verified_children=1,
                 pool_original_receipt_no='FICT-ONLINE-RECEIPT', pool_first_entry_at=payload['first_entry_at'],
                 pool_receipt_photo_mime='image/png',
                 pool_receipt_photo_base64=base64.b64encode(b'\x89PNG\r\n\x1a\nfictional-later').decode())
    confirmed = c.post(path+'/review', headers=eh(1), json=proof)
    assert confirmed.status_code == 200, confirmed.text
    expected = dict(receipt_count=1, centavos=25025, adults=1, children=1)
    assert read().json()['gcash'] == dict(submitted=expected, verified=None)
    tx = MoneyTransaction(direction='in', financial_account_id=501, amount=250.25, module='other_income',
                          category='Fictional Pool Online', subcategory='Admissions', level3_item='Pool Online',
                          transaction_date=day, payment_method='gcash', reference_no='FICT-GCASH-CLOSE-1',
                          status='posted', posted_at=day)
    db.add(tx)
    db.commit()
    assert read().json()['gcash'] == dict(submitted=expected, verified=None)
    link = dict(request_key='dddddddd-0000-4000-8000-000000000001', expected_revision=2,
                existing_transaction_id=tx.id, reason='Exact fictional credit and purpose verified')
    for _ in range(2):
        assert c.post(path+'/pool-link-canonical', headers=eh(1), json=link).status_code == 200
        assert read().json()['gcash'] == dict(submitted=expected, verified=expected)
    assert db.query(MoneyTransaction).count() == 2


def add_settlement(db, day, reference):
    from app.models.entities import Record, RecordSettlement

    record = Record(module_slug='events', module_name='Events', category='Fictional event',
                    bucket='Deposits', item='Deposit', transaction_date=day)
    settlement = RecordSettlement(record=record, settlement_date=day, amount=450,
                                  payment_method='cash', reference_no=reference)
    db.add(settlement)
    db.flush()


def test_pool_cash_holds_when_original_receipt_also_settles_a_record(ctx, monkeypatch):
    db, client, _, _ = ctx
    _, payload, _, _ = open_day(ctx, monkeypatch)
    day = payload['business_date']
    read = intraday_client(ctx, monkeypatch, day)
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED', 'true')
    result = client.post(PATH+'/submit', headers=h(11), json=entry(receipt_no='FICT-CASH-02'))
    assert result.status_code == 200
    assert read().json()['cash']['submitted']['receipt_count'] == 2
    add_settlement(db, day, 'FICT-CASH-02')
    assert read().status_code == 503


def test_parent_bank_receipts_are_separate_and_pending_until_verified(ctx, monkeypatch):
    db, client, state, _ = ctx
    tx, payload, closing, p = open_day(ctx, monkeypatch)
    day = payload['business_date']
    read = intraday_client(ctx, monkeypatch, day)
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED','true')
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_BANK_ENABLED','true')
    state['id']=1
    assert client.post(CASH+'/receipt/'+str(tx.id),headers=ph(1),json=payload).status_code==200
    assert client.post(CASH+'/close',headers=ph(1),json=closing).status_code==200
    state['id']=11
    # The pool already has a confirmed 3-adult cash receipt; report a separate
    # bank transfer, not a GCash receipt and not a second cash entry.
    bank = dict(p, method='bank_transfer', amount='250.00',
                online_reference='FICT-BANK-CLOSE-1', issuer_receipt_no='FICT-BANK-RECEIPT',
                reported_destination_key='owner_bpi')
    submitted = client.post(E+'/submit', headers=eh(11), json=bank)
    assert submitted.status_code == 200, submitted.text
    expected = dict(receipt_count=1, centavos=25000, adults=1, children=1)
    first = read()
    assert first.status_code == 200, first.text
    assert first.json()['bank'] == dict(submitted=expected, verified=None)
    assert first.json()['gcash'] == dict(submitted=None, verified=None)
    assert first.json()['cash']['submitted']==first.json()['cash']['verified']==dict(receipt_count=1,centavos=45000,adults=3,children=0)
    print('BANK_WIRE:' + json.dumps({'stage':'pending','payload':first.json()}))
    assert 'FICT-BANK' not in first.text and 'owner_bpi' not in first.text
    credit = MoneyTransaction(direction='in', financial_account_id=503, amount=250,
                              module='other_income', category='Fictional Pool Online',
                              subcategory='Admissions', level3_item='Pool Online', transaction_date=day,
                              payment_method='bank_transfer', reference_no='FICT-BANK-CLOSE-1',
                              status='posted', posted_at=day)
    db.add(credit);db.commit()
    # An exact posted bank line is not itself an independent receipt link.
    assert read().status_code == 503
    state['id']=1
    review={'expected_revision':1,'action':'link_existing','reason':'Independent fictional original bank credit verified',
       'credit_date':day,'credit_amount':'250.00','credit_reference':'FICT-BANK-CLOSE-1','receiving_account_id':503,
       'existing_transaction_id':credit.id,'pool_verified_adults':1,'pool_verified_children':1,
       'pool_original_receipt_no':'FICT-BANK-RECEIPT','pool_first_entry_at':payload['first_entry_at'],
       'pool_receipt_photo_mime':'image/png','pool_receipt_photo_base64':base64.b64encode(b'\x89PNG\r\n\x1a\nfictional-bank-receipt').decode()}
    reviewed=client.post(E+'/owner/'+str(submitted.json()['id'])+'/review', headers=eh(1), json=review)
    assert reviewed.status_code==200,reviewed.text
    ready=read()
    assert ready.json()['bank'] == dict(submitted=expected,verified=expected)
    print('BANK_WIRE:' + json.dumps({'stage':'linked','payload':ready.json()}))
    totals={'cash':dict(receipt_count=1,adults=3,children=0,centavos=45000),
            'gcash':dict(receipt_count=0,adults=0,children=0,centavos=0),
            'bank_transfer':expected}
    cert={'business_date':day,'selected_transaction_ids':[tx.id,credit.id],'totals':totals,'no_adjustments':True,
          'registry_note':'Complete original fictional bank and cash register inspected independently',
          'register_mime':'application/pdf','register_base64':base64.b64encode(b'%PDF-1.4\nfictional-bank-complete-register').decode(),
          'request_key':'eeeeeeee-0000-4000-8000-000000000005'}
    saved=client.post(C+'/certify',headers=rh(1),json=cert)
    assert saved.status_code==200,saved.text
    final=read()
    assert final.status_code==200 and final.json()['coverage']=='complete_pool_receipt_evidence',final.text
    assert final.json()['bank']==dict(centavos=25000,adults=1,children=1)
    assert final.json()['gcash']==dict(centavos=0,adults=0,children=0)
    print('BANK_WIRE:' + json.dumps({'stage':'complete','payload':final.json()}))
    receipt_key='Fict-ReceiptKey-Kd69BZ5rVLq7HwAT38'
    monkeypatch.setenv('ACCOUNTING_POOL_COMPLETE_EXPORT_ENABLED','true')
    monkeypatch.setenv('ACCOUNTING_POOL_RECEIPTS_KEY',receipt_key)
    monkeypatch.setenv('ACCOUNTING_POOL_RECEIPTS_STABLE_MAPPING_ENABLED','true')
    source=TestClient(app,client=('127.0.0.1',12345)).get(
        '/api/integrations/reception/pool-receipts/'+day,headers={'X-Pool-Receipts-Key':receipt_key})
    assert source.status_code==200,source.text
    print('BANK_WIRE:' + json.dumps({'stage':'owner_receipts','payload':source.json()}))
    assert db.query(MoneyTransaction).count()==2
    monkeypatch.delenv('ACCOUNTING_PARENT_POOL_BANK_ENABLED')
    assert 'bank' not in read().json()
    monkeypatch.setenv('ACCOUNTING_PARENT_POOL_BANK_ENABLED','true')
    credit.is_reversed=True;db.commit()
    held=read()
    assert held.status_code==503 and 'centavos' not in held.text
    print('BANK_WIRE:' + json.dumps({'stage':'held','payload':held.json()}))
