from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import pytest
from sqlalchemy import select

from test_daily_cash_entry import ctx, entry, h, PATH
from app.models.entities import FinancialAccount, MoneyTransaction, AccountTransfer, CashReconciliation
from app.models.cash_custody import CashCustodyObservation
from app.models.pool_cash_certification import PoolFirstEntryEvidence, PoolCashCloseEvidence
from app.services import pool_cash_certification as pool

P='/api/pool-cash-certification/owner'
ENTRY_UUID='aaaaaaaa-0000-4000-8000-000000000001'
CLOSE_UUID='aaaaaaaa-0000-4000-8000-000000000002'

def ph(uid):return {'X-Pool-Cash-Operator':str(uid)}


def fixture_window(ctx,monkeypatch):
    db,client,state,scope=ctx
    submitted=client.post(PATH+'/submit',json=entry(),headers=h(11))
    assert submitted.status_code==200,submitted.text
    tx=db.get(MoneyTransaction,submitted.json()['id'])
    captured=datetime.fromisoformat(tx.transaction_at)
    local=captured.astimezone(pool.MANILA)
    # Use the actual synthetic capture day, but test closing at a fixed
    # future point of the same fictional operating window.
    if local.hour==23 and local.minute>=57:pytest.skip('Synthetic clock is at calendar boundary')
    start=local.replace(hour=0,minute=0,second=0,microsecond=0)
    end=local.replace(second=0,microsecond=0)+timedelta(minutes=2)
    state['id']=1
    reviewed=client.post(PATH+'/owner/'+str(tx.id)+'/review',json={'decision':'approve','receipt_no':'FICT-REC-1',
         'amount':'450','reason':'Independent original fictional receipt checked','pool_adults':3,'pool_children':0},headers=h(1))
    assert reviewed.status_code==200,reviewed.text
    monkeypatch.setenv('ACCOUNTING_POOL_CASH_CERTIFICATION_ENABLED','true')
    monkeypatch.setenv('ACCOUNTING_POOL_CASH_WINDOW_JSON',json.dumps({'key':'pool','start':start.strftime('%H:%M'),
                        'end':end.strftime('%H:%M'),'mapping_revision':'fixture-v1'}))
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_ENABLED','true')
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_SCOPE_JSON',json.dumps({
        'accounts':scope['accounts'],'staff':{'11':{'username':'fictional-reception','staff_id':'101',
          'department':'Reception','accounts':['pool_money']}},'reviewers':scope['reviewers']}))
    monkeypatch.setattr(pool,'now',lambda:end+timedelta(seconds=20))
    # Receipt validator and mandatory malware scanner are reused from the
    # existing evidence service; this isolated API proof uses fake bytes only.
    monkeypatch.setattr(pool,'_photo',lambda payload:(b'fictional receipt image',sha256(b'fictional receipt image').hexdigest()))
    payload={'business_date':local.date().isoformat(),'receipt_no':'FICT-REC-1','amount':'450.00','adults':3,'children':0,
             'first_entry_at':captured.isoformat(),'proof_note':'Original first-entry receipt inspected independently',
             'photo_mime':'image/png','photo_base64':'RmljdGlvbmFs','request_key':ENTRY_UUID}
    custody=CashCustodyObservation(account_id=21,account_key='pool_money',account_code='FICT-POOL',active_account_id=None,
       actor_id=11,actor_username='fictional-reception',staff_id='101',request_key='aaaaaaaa-0000-4000-8000-000000000003',
       business_date=local.date().isoformat(),opening_amount=Decimal('100'),opened_at=start.isoformat(),opening_note='Fictional opening',
       closing_amount=Decimal('550'),closed_at=(end+timedelta(seconds=5)).isoformat(),closing_business_date=local.date().isoformat(),
       closing_note='Fictional closing',reviewer_id=1,reviewer_username='fictional-owner',
       reviewed_at=(end+timedelta(seconds=10)).isoformat(),review_decision='verified',review_reason='Independent fictional cash count')
    db.add(custody);db.commit()
    close={'business_date':local.date().isoformat(),'custody_id':custody.id,'expected_receipt_count':1,'expected_cash':'450',
           'proof_note':'Independent receipt register and closing cash checked','request_key':CLOSE_UUID}
    return tx,payload,close


def test_owner_cash_proof_and_close_are_durable_not_full_reconciliation(ctx,monkeypatch):
    db,client,state,_=ctx
    tx,payload,close=fixture_window(ctx,monkeypatch)
    path=P+'/receipt/'+str(tx.id)
    day=P+'/'+payload['business_date']
    state['id']=11
    assert client.get(day,headers=ph(11)).status_code==403
    assert client.post(path,headers=ph(11),json=payload).status_code==403
    state['id']=1
    assert client.get(day,headers=ph(11)).status_code==409
    assert client.post(P+'/close',headers=ph(1),json=close).status_code==409
    assert client.post(path,headers=ph(1),json={**payload,'adults':4}).status_code==409
    assert client.post(path,headers=ph(1),json={**payload,'first_entry_at':'2000-01-01T12:00:00+08:00'}).status_code==409
    result=client.post(path,headers=ph(1),json=payload)
    assert result.status_code==200,result.text
    assert client.post(path,headers=ph(1),json=payload).json()['id']==result.json()['id']
    assert client.post(path,headers=ph(1),json={**payload,'proof_note':'Changed proof note independently'}).status_code==409
    assert len(db.execute(select(PoolFirstEntryEvidence)).scalars().all())==1
    assert client.get(day,headers=ph(1)).json()['receipts'][0]['proof_valid'] is True
    assert client.post(P+'/close',headers=ph(1),json={**close,'expected_cash':'449'}).status_code==409
    certified=client.post(P+'/close',headers=ph(1),json=close)
    assert certified.status_code==200,certified.text
    proof=certified.json()
    assert proof['cash_centavos']==45000 and proof['adults']==3 and proof['children']==0 and proof['complete'] is False
    assert proof['other_tenders']=='Unavailable'
    assert client.post(P+'/close',headers=ph(1),json=close).json()==proof
    assert client.get(day,headers=ph(1)).json()['cash_close']==proof
    assert len(db.execute(select(PoolCashCloseEvidence)).scalars().all())==1
    assert len(db.execute(select(MoneyTransaction)).scalars().all())==1
    assert db.get(FinancialAccount,21).current_balance==550
    assert not db.execute(select(AccountTransfer)).scalars().all()
    assert not db.execute(select(CashReconciliation)).scalars().all()
    # A later changed canonical source cannot be presented as a live close.
    tx.notes+='\\nchanged later';db.commit()
    assert client.get(day,headers=ph(1)).json()['cash_close'] is None
    assert len(db.execute(select(PoolCashCloseEvidence)).scalars().all())==1



@pytest.mark.parametrize('changed', [
    {'opening_denominations':{'bill_50':1}},
    {'closing_denominations':{'bill_500':1}},
    {'closing_denominations':{'bill_500':1,'unknown':1}},
])
def test_late_inconsistent_denomination_proof_holds_certified_cash_close(ctx,monkeypatch,changed):
    db,client,state,_=ctx
    tx,payload,close=fixture_window(ctx,monkeypatch)
    box=db.get(CashCustodyObservation,close['custody_id'])
    box.opening_denominations={'bill_100':1}
    box.closing_denominations={'bill_500':1,'bill_50':1}
    db.commit()
    assert client.post(P+'/receipt/'+str(tx.id),headers=ph(1),json=payload).status_code==200
    certified=client.post(P+'/close',headers=ph(1),json=close)
    assert certified.status_code==200,certified.text
    day=P+'/'+payload['business_date']
    assert client.get(day,headers=ph(1)).json()['cash_close']==certified.json()
    # An isolated legacy/changed stored breakdown has the same gross amounts
    # but is no longer independently verifiable. Do not publish old close.
    with db.begin_nested() as savepoint:
        for name,value in changed.items():setattr(box,name,value)
        db.flush()
        held=client.get(day,headers=ph(1)).json()
        assert held['cash_close'] is None and held['latest_close_id']==certified.json()['id']
        assert client.post(P+'/close',headers=ph(1),json=close).status_code==409
        savepoint.rollback()
    assert client.get(day,headers=ph(1)).json()['cash_close']==certified.json()
    assert db.query(PoolCashCloseEvidence).count()==1
    assert db.query(MoneyTransaction).count()==1
    assert db.query(AccountTransfer).count()==db.query(CashReconciliation).count()==0


def test_default_off_and_source_drift(ctx,monkeypatch):
    db,client,state,_=ctx
    tx,payload,close=fixture_window(ctx,monkeypatch)
    path=P+'/receipt/'+str(tx.id)
    monkeypatch.setenv('ACCOUNTING_POOL_CASH_CERTIFICATION_ENABLED','false')
    assert client.post(path,headers=ph(1),json=payload).status_code==404
    monkeypatch.setenv('ACCOUNTING_POOL_CASH_CERTIFICATION_ENABLED','true')
    db.get(FinancialAccount,21).name='Pool Cafe';db.commit()
    assert client.post(path,headers=ph(1),json=payload).status_code==409
    assert not db.execute(select(PoolFirstEntryEvidence)).scalars().all()


def test_pool_transfer_source_is_visible_but_never_admitted_as_receipt_or_closed(ctx,monkeypatch):
    db,client,state,_=ctx
    tx,payload,close=fixture_window(ctx,monkeypatch)
    day=P+'/'+payload['business_date']
    path=P+'/receipt/'+str(tx.id)
    assert client.post(path,headers=ph(1),json=payload).status_code==200
    certified=client.post(P+'/close',headers=ph(1),json=close)
    assert certified.status_code==200,certified.text
    assert client.get(day,headers=ph(1)).json()['transfer_review']=={'state':'none','records':[],'truncated':False}
    transfer=AccountTransfer(transfer_date=payload['business_date'],transfer_at=payload['business_date']+'T09:10',
        from_account_id=21,to_account_id=22,amount=50,reference_no='FICT-TRANSFER-1',status='posted',
        posted_at=payload['business_date'],created_by='fictional-owner',approved_by='fictional-owner',is_reversed=False)
    db.add(transfer);db.commit()
    transfer_id=transfer.id
    result=client.get(day,headers=ph(1))
    assert result.status_code==200,result.text
    out=result.json()
    assert out['cash_close'] is None and out['latest_close_id']==certified.json()['id']
    # Amount is the exact decimal value; the persisted scale may be four places.
    review=out['transfer_review']
    assert Decimal(review['records'][0]['amount_reported'])==Decimal('50')
    assert review=={'state':'held','truncated':False,'records':[{
        'id':transfer_id,'reference_no':'FICT-TRANSFER-1','from_account_id':21,'to_account_id':22,
        'movement_time_reported':payload['business_date']+'T09:10','amount_reported':review['records'][0]['amount_reported'],
        'status_reported':'posted','reversed':False,'distinct_ledger_actors':False}]}
    assert len(out['receipts'])==1 and out['receipts'][0]['receipt_no']=='FICT-REC-1'
    assert client.post(P+'/close',headers=ph(1),json=close).status_code==409
    state['id']=11
    assert client.get(day,headers=ph(11)).status_code==403
    assert len(db.execute(select(PoolCashCloseEvidence)).scalars().all())==1
    assert len(db.execute(select(MoneyTransaction)).scalars().all())==1
    assert len(db.execute(select(AccountTransfer)).scalars().all())==1
    assert not db.execute(select(CashReconciliation)).scalars().all()
