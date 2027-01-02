import copy
import uuid
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import deps,integration_review
from app.db.database import Base,get_db
from app.models.entities import FinancialAccount,MoneyTransaction,JournalEntry,JournalLine,Payable,Receivable,IntegrationReviewItem
from app.schemas.integration_review import IntegrationReviewCreate,IntegrationReviewDecision
from app.services.integration_review_service import create_review_item,accept_item,paginated_review_items
from app.services.expected_delivery_reference import preview_delivery


def uid(): return str(uuid.uuid4())


def payload(delivery_id=None, qty='2', cost='100', ref='TEST-PREPAID', mode='prepaid', reject='0'):
    receipt_id=uid()
    data={'delivery_id':delivery_id or uid(),'receipt_id':receipt_id,'stock_document_id':uid(),'supplier_id':uid(),
          'payment_mode':mode,'payment_reference':ref if mode=='prepaid' else None,'payment_evidence':'synthetic proof' if mode=='prepaid' else None,
          'cod_amount_due':'100' if mode=='cod' else None,'currency':'PHP','reconciliation_status':'pending',
          'lines':[{'item_id':uid(),'accepted_quantity':qty,'rejected_quantity':reject,'unit_cost':cost}]}
    return dict(source_app='inventory',source_event_id=uid(),source_entity_type='expected_delivery_receipt',source_entity_id=receipt_id,
                source_revision=1,financial_effect='reference_only',amount=0,currency='PHP',correlation_id=receipt_id,
                idempotency_key='expected-delivery-receipt:'+receipt_id,
                proposed_links={'target_type':'expected_delivery_receipt','target_id':receipt_id,'accepted_value':str(float(qty)*float(cost))},
                payload={'event_type':'procurement.expected_delivery.'+mode+'_received','data':data})


@pytest.fixture
def db():
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db: yield db
    engine.dispose()


def original(db,ref='TEST-PREPAID',amount=300,status='posted',currency='PHP',direction='out'):
    account=FinancialAccount(name=uid(),code=uid(),account_type='bank',currency=currency)
    journal=JournalEntry(entry_date='2026-12-20',status='posted')
    db.add_all([account,journal]);db.flush()
    db.add_all([JournalLine(journal_entry_id=journal.id,account_code='1000',account_name='Bank',debit=0,credit=amount),
                JournalLine(journal_entry_id=journal.id,account_code='5000',account_name='Purchase',debit=amount,credit=0)])
    tx=MoneyTransaction(financial_account_id=account.id,direction=direction,amount=amount,reference_no=ref,status=status,transaction_date='2026-12-20',journal_entry_id=journal.id)
    db.add(tx);db.commit();return tx


def intake(db,p): return create_review_item(db,IntegrationReviewCreate(**p))

def counts(db): return [db.query(model).count() for model in (MoneyTransaction,JournalEntry,JournalLine,Payable,Receivable)]


def test_prepaid_link_no_financial_posting_and_replay(db):
    tx=original(db); before=counts(db)
    p=payload(); item=intake(db,p)
    assert item['delivery_reconciliation']['status']=='matched_original_payment'
    assert item['amount']==0 and item['delivery_reconciliation']['unallocated_after_receipt']=='100.00'
    result=accept_item(db,item['id'],IntegrationReviewDecision(original_payment_id=tx.id),'financial-reviewer')
    assert counts(db)==before
    assert result['accepted_transaction_id'] is None and result['accepted_payable_id'] is None
    assert result['delivery_reconciliation']['original_transaction_id']==tx.id
    assert result['delivery_reconciliation']['refund_review_required']
    assert intake(db,p)['id']==item['id']
    assert accept_item(db,item['id'],IntegrationReviewDecision(original_payment_id=tx.id),'financial-reviewer')['id']==item['id']
    assert db.query(IntegrationReviewItem).count()==1 and counts(db)==before
    changed=copy.deepcopy(p);changed['payload']['data']['payment_evidence']='altered'
    with pytest.raises(ValueError,match='reused'):
        intake(db,changed)
    db.rollback()
    tx.is_reversed=True;db.commit()
    assert preview_delivery(db,db.get(IntegrationReviewItem,item['id']))['status']=='linked_payment_exception'


@pytest.mark.parametrize('kind',['missing','ambiguous','reversed','draft','wrong_currency','incoming'])
def test_unmatched_original_remains_pending_and_never_posts(db,kind):
    if kind=='ambiguous': original(db);original(db)
    elif kind=='reversed':
        tx=original(db);tx.is_reversed=True;db.commit()
    elif kind=='draft': original(db,status='draft')
    elif kind=='wrong_currency': original(db,currency='USD')
    elif kind=='incoming': original(db,direction='in')
    before=counts(db); item=intake(db,payload())
    assert not item['delivery_reconciliation']['can_link']
    with pytest.raises(ValueError):
        accept_item(db,item['id'],IntegrationReviewDecision(original_payment_id=1),'reviewer')
    db.rollback()
    assert db.get(IntegrationReviewItem,item['id']).status=='ready_for_review'
    assert counts(db)==before


def test_partial_receipts_cannot_exceed_original_or_cross_delivery(db):
    tx=original(db);before=counts(db);delivery=uid()
    first=intake(db,payload(delivery,qty='2'))
    accept_item(db,first['id'],IntegrationReviewDecision(original_payment_id=tx.id),'reviewer')
    other=intake(db,payload(qty='1'))
    assert other['delivery_reconciliation']['status']=='payment_already_allocated'
    too_much=intake(db,payload(delivery,qty='2'))
    assert too_much['delivery_reconciliation']['status']=='amount_exception'
    second=intake(db,payload(delivery,qty='1'))
    assert second['delivery_reconciliation']['unallocated_after_receipt']=='0.00'
    accept_item(db,second['id'],IntegrationReviewDecision(original_payment_id=tx.id),'reviewer')
    assert counts(db)==before


@pytest.mark.parametrize('overrides',[{'financial_effect':'payable','amount':200},{'amount':200},{'source_app':'pos'},{'source_revision':2},{'proposed_account_id':1},{'proposed_journal':{'lines':[]}}])
def test_invalid_delivery_cannot_be_reclassified_into_posting(db,overrides):
    p=payload();p.update(overrides)
    before=counts(db)
    with pytest.raises(ValueError): intake(db,p)
    assert counts(db)==before and db.query(IntegrationReviewItem).count()==0


def test_cod_and_all_rejected_are_separate_pending_review(db):
    tx=original(db);before=counts(db)
    cod=intake(db,payload(mode='cod'))
    assert cod['delivery_reconciliation']['status']=='cod_review_required'
    rejected=intake(db,payload(qty='0',reject='2'))
    assert rejected['delivery_reconciliation']['status']=='amount_exception'
    assert rejected['delivery_reconciliation']['refund_review_required']
    assert counts(db)==before


def test_private_delivery_not_visible_or_actionable_to_reception(db,monkeypatch):
    actor=SimpleNamespace(role='cashier',username='test-cashier',permissions={'review_inbox.view','review_inbox.act'})
    app=FastAPI();app.include_router(integration_review.router,prefix='/review')
    app.dependency_overrides[get_db]=lambda:db
    app.dependency_overrides[deps.get_current_user]=lambda:actor
    monkeypatch.setattr(deps,'get_user_permission_keys',lambda _db,user:user.permissions)
    client=TestClient(app)
    item=intake(db,payload())
    assert client.get('/review/page').json()['total']==0
    assert client.get('/review').json()==[]
    assert client.get('/review/summary').json()['needs_review']==0
    assert client.get(f"/review/{item['id']}").status_code==404
    assert client.post(f"/review/{item['id']}/accept",json={'original_payment_id':1}).status_code==404
    actor.permissions={'review_inbox.view','review_inbox.act','integrations.manage'}
    assert client.get('/review/page').json()['total']==1
    assert client.get(f"/review/{item['id']}").json()['payload']['data']['payment_evidence']=='synthetic proof'
    assert client.post('/review/intake',json=payload()).status_code==403


def cod_report(delivery,ref='TEST-PREPAID'):
    report=uid()
    return {'source_app':'inventory','source_event_id':uid(),'source_entity_type':'expected_delivery_cod_payment',
            'source_entity_id':report,'source_revision':1,'financial_effect':'reference_only','amount':0,'currency':'PHP',
            'proposed_links':{'target_type':'expected_delivery_cod_payment','target_id':report},
            'payload':{'event_type':'procurement.expected_delivery.cod_payment_reported','data':{
                'payment_report_id':report,'delivery_id':delivery,'payment_mode':'cod','authorized_amount':'300',
                'actual_amount':'300','payment_reference':ref,'payment_evidence':'synthetic actual COD proof',
                'discrepancy':None,'currency':'PHP'}}}


def test_cod_actual_report_owner_link_and_separate_receipt_no_new_payment(db,monkeypatch):
    tx=original(db); before=counts(db); delivery=uid()
    receipt=intake(db,payload(delivery,qty='2',mode='cod'))
    report=intake(db,cod_report(delivery))
    assert report['delivery_reconciliation']['status']=='matched_cod_payment'
    assert receipt['delivery_reconciliation']['status']=='cod_review_required'
    actor=SimpleNamespace(role='accounting_admin',username='test-reviewer',permissions={'review_inbox.view','review_inbox.act','integrations.manage'})
    app=FastAPI();app.include_router(integration_review.router,prefix='/review')
    app.dependency_overrides[get_db]=lambda:db
    app.dependency_overrides[deps.get_current_user]=lambda:actor
    monkeypatch.setattr(deps,'get_user_permission_keys',lambda _db,user:user.permissions)
    client=TestClient(app)
    assert client.post(f"/review/{report['id']}/accept",json={'original_payment_id':tx.id}).status_code==403
    actor.role='owner'
    response=client.post(f"/review/{report['id']}/accept",json={'original_payment_id':tx.id})
    assert response.status_code==200,response.text
    assert response.json()['delivery_reconciliation']['status']=='linked_cod_payment'
    receipt_detail=client.get(f"/review/{receipt['id']}").json()['delivery_reconciliation']
    assert receipt_detail['status']=='matched_cod_receipt'
    response=client.post(f"/review/{receipt['id']}/accept",json={'original_payment_id':tx.id})
    assert response.status_code==200,response.text
    assert response.json()['delivery_reconciliation']['status']=='linked_cod_receipt'
    assert counts(db)==before
    other=intake(db,payload(qty='1'))
    assert other['delivery_reconciliation']['status']=='payment_already_allocated'



def test_cod_competing_payment_reports_cannot_become_two_originals(db):
    import json
    first_tx=original(db,ref='FICT-COD-FIRST')
    second_tx=original(db,ref='FICT-COD-SECOND')
    delivery=uid()
    receipt=intake(db,payload(delivery,qty='2',mode='cod'))
    first=intake(db,cod_report(delivery,'FICT-COD-FIRST'))
    second=intake(db,cod_report(delivery,'FICT-COD-SECOND'))
    assert first['delivery_reconciliation']['status']==second['delivery_reconciliation']['status']=='matched_cod_payment'
    before=counts(db)
    result=accept_item(db,first['id'],IntegrationReviewDecision(original_payment_id=first_tx.id),'owner')
    assert result['delivery_reconciliation']['status']=='linked_cod_payment'
    accept_item(db,receipt['id'],IntegrationReviewDecision(original_payment_id=first_tx.id),'owner')
    second_row=db.get(IntegrationReviewItem,second['id'])
    assert preview_delivery(db,second_row)['status']=='cod_review_required'
    with pytest.raises(ValueError,match='Another accepted COD payment report'):
        accept_item(db,second['id'],IntegrationReviewDecision(original_payment_id=second_tx.id),'owner')
    db.rollback()
    assert db.get(IntegrationReviewItem,second['id']).status=='ready_for_review'
    assert preview_delivery(db,db.get(IntegrationReviewItem,receipt['id']))['status']=='linked_cod_receipt'
    assert counts(db)==before
    # Simulate previously accepted competing documentary evidence in isolation.
    # The earlier implementation selected the first report arbitrarily; both
    # accepted links and their shared receipt must now become review-required.
    second_row=db.get(IntegrationReviewItem,second['id'])
    previous=second['delivery_reconciliation']
    with db.begin_nested() as savepoint:
        second_row.status='accepted'
        second_row.validation_json=json.dumps({'delivery_reconciliation':{
            **previous,'status':'linked_cod_payment','can_link':False}})
        db.flush()
        for review_id in (first['id'],second['id'],receipt['id']):
            proof=preview_delivery(db,db.get(IntegrationReviewItem,review_id))
            assert proof['status']=='cod_review_required' and proof['can_link'] is False
        savepoint.rollback()
    assert preview_delivery(db,db.get(IntegrationReviewItem,receipt['id']))['status']=='linked_cod_receipt'
    # A payment for another delivery is unaffected.
    third=intake(db,cod_report(uid(),'FICT-COD-SECOND'))
    assert third['delivery_reconciliation']['status']=='matched_cod_payment'
    assert counts(db)==before


def test_cod_missing_reference_and_mismatch_stay_nonposting(db):
    original(db)
    item=intake(db,cod_report(uid(),None))
    assert item['delivery_reconciliation']['status']=='cod_review_required'
    mismatch=cod_report(uid())
    mismatch['payload']['data']['actual_amount']='200'
    mismatch['payload']['data']['discrepancy']='supplier reduced amount'
    item=intake(db,mismatch)
    assert item['delivery_reconciliation']['status']=='amount_exception'
    bad=cod_report(uid())
    bad['payload']['data']['actual_amount']='301'
    with pytest.raises(ValueError,match='authorization|authorized'):
        intake(db,bad)


def staff_purchase(id=1,paid=True,reference='STAFF-RECEIPT-A'):
    state='pending_staff_reimbursement_review' if paid else 'pending_supplier_outstanding_review'
    return dict(source_app='operations',source_event_id=f'staff-supply-purchase:{id}:owner-approved',
                source_entity_type='staff_supply_purchase',source_entity_id=str(id),source_revision=1,
                financial_effect='reference_only',amount=0,currency='PHP',
                proposed_links={'target_type':'staff_supply_purchase','target_id':str(id),'payment_review_status':state,'actual_amount':'125.00'},
                payload={'event_type':'procurement.staff_purchase.owner_reviewed','aggregate_type':'staff_supply_purchase',
                         'aggregate_id':str(id),'data':{'staff_purchase_id':str(id),'submitted_by_operations_user_id':10,
                           'submitted_by_name':'Synthetic staff','reviewed_by_owner_id':1,'reviewed_by_owner_name':'Synthetic owner',
                           'reviewed_at':'2026-12-23T20:30:00+00:00','paid':paid,'actual_amount':'125.00',
                           'supplier_name':'Synthetic supplier' if not paid else None,'receipt_reference':reference,
                           'item_description':'Practice supplies','payment_reference':'STAFF-PAYMENT-A' if paid else None,
                           'owner_review_note':'Approved for accounting follow-up only','currency':'PHP','reconciliation_status':state}})


def test_staff_paid_and_supplier_unpaid_distinct_pending_review_never_post(db):
    before=counts(db)
    paid=staff_purchase()
    item=intake(db,paid)
    assert item['delivery_reconciliation']['status']=='pending_reimbursement_review'
    assert item['amount']==0 and item['status']=='ready_for_review'
    assert intake(db,paid)['id']==item['id']
    unpaid=intake(db,staff_purchase(2,False,'SUPPLIER-INVOICE-B'))
    assert unpaid['delivery_reconciliation']['status']=='pending_supplier_invoice_review'
    assert unpaid['proposed_links']['supplier_name']=='Synthetic supplier'
    with pytest.raises(ValueError,match='already belongs'):
        intake(db,staff_purchase(3,False,'staff-receipt-a'))
    for record in (item,unpaid):
        with pytest.raises(ValueError):
            accept_item(db,record['id'],IntegrationReviewDecision(original_payment_id=1),'reviewer')
        db.rollback()
    assert counts(db)==before
    assert paginated_review_items(db,include_private_deliveries=False)['total']==0


def test_exact_producer_payloads_from_inventory_accept_and_reconcile(db,monkeypatch):
    import json
    from pathlib import Path
    from app.core.settings import settings
    envelopes=json.loads((Path(__file__).parent/'fixtures'/'expected_delivery_producer_envelopes.json').read_text())
    actor=SimpleNamespace(role='owner',username='synthetic-owner',permissions={'review_inbox.view','review_inbox.act','integrations.manage'})
    app=FastAPI();app.include_router(integration_review.router,prefix='/review')
    app.dependency_overrides[get_db]=lambda:db
    app.dependency_overrides[deps.get_current_user]=lambda:actor
    monkeypatch.setattr(deps,'get_user_permission_keys',lambda _db,user:user.permissions)
    monkeypatch.setattr(settings,'integration_api_key','synthetic-private-integration-key-for-test')
    client=TestClient(app)
    ids={}
    for envelope in envelopes:
        response=client.post('/review/service-intake',json=envelope,headers={'X-Integration-Api-Key':'synthetic-private-integration-key-for-test'})
        assert response.status_code==200,response.text
        ids[envelope['payload']['event_type']]=response.json()['id']
    prepaid=original(db,'PRIVATE PAY REF',250);cod=original(db,'SYNTHETIC-COD-PAY-REF',250)
    before=counts(db)
    for kind,tx in [('prepaid_received',prepaid),('cod_payment_reported',cod),('cod_received',cod)]:
        url=f"/review/{ids['procurement.expected_delivery.'+kind]}/accept"
        response=client.post(url,json={'original_payment_id':tx.id})
        assert response.status_code==200,response.text
    assert counts(db)==before
    assert db.query(IntegrationReviewItem).count()==3
    actor.role='cashier'; actor.permissions={'review_inbox.view','review_inbox.act'}
    assert client.get('/review/page',params={'q':'PRIVATE PAY REF'}).json()['total']==0
    assert client.get('/review/page').json()['total']==0


def test_exact_staff_producer_envelopes_are_pending_not_posted(db,monkeypatch):
    import json
    from pathlib import Path
    from app.core.settings import settings
    actor=SimpleNamespace(role='owner',username='synthetic-owner',permissions={'review_inbox.view','review_inbox.act','integrations.manage'})
    app=FastAPI();app.include_router(integration_review.router,prefix='/review')
    app.dependency_overrides[get_db]=lambda:db
    app.dependency_overrides[deps.get_current_user]=lambda:actor
    monkeypatch.setattr(deps,'get_user_permission_keys',lambda _db,user:actor.permissions)
    monkeypatch.setattr(settings,'accounting_staff_purchase_key','synthetic-private-staff-purchase-key-for-test')
    client=TestClient(app)
    envelopes=json.loads((Path(__file__).parent/'fixtures'/'staff_purchase_producer_envelopes.json').read_text())
    before=counts(db)
    for envelope,expected in zip(envelopes,['pending_reimbursement_review','pending_supplier_invoice_review']):
        response=client.post('/review/service-intake/staff-purchases',json=envelope,headers={'X-Staff-Purchase-Api-Key':'synthetic-private-staff-purchase-key-for-test'})
        assert response.status_code==200,response.text
        ack=response.json()
        assert set(ack)=={'id','status','source_event_id','idempotency_key'}
        item=client.get(f"/review/{ack['id']}").json()
        assert item['delivery_reconciliation']['status']==expected and item['status']=='ready_for_review'
        assert client.post(f"/review/{item['id']}/accept",json={}).status_code==400
    assert counts(db)==before
    actor.role='cashier';actor.permissions={'review_inbox.view','review_inbox.act'}
    assert client.get('/review/page').json()['total']==0


def test_staff_existing_reimbursement_is_referenced_not_repaid(db,monkeypatch):
    tx=original(db,ref='ACTUAL-REIMBURSEMENT',amount=125)
    tx.linked_record_type='staff_supply_purchase'; tx.linked_record_id=1
    tx.counterparty_name='Synthetic staff'; tx.category='Staff reimbursement';db.commit()
    before=counts(db)
    item=intake(db,staff_purchase())
    assert item['delivery_reconciliation']['status']=='matched_staff_reimbursement'
    actor=SimpleNamespace(role='accounting_admin',username='synthetic-reviewer',permissions={'review_inbox.view','review_inbox.act','integrations.manage'})
    app=FastAPI();app.include_router(integration_review.router,prefix='/review')
    app.dependency_overrides[get_db]=lambda:db
    app.dependency_overrides[deps.get_current_user]=lambda:actor
    monkeypatch.setattr(deps,'get_user_permission_keys',lambda _db,user:actor.permissions)
    client=TestClient(app)
    endpoint=f"/review/{item['id']}/accept"
    assert client.post(endpoint,json={'original_payment_id':tx.id}).status_code==403
    actor.role='owner'
    assert client.post(endpoint,json={'original_payment_id':tx.id+1}).status_code==400
    result=client.post(endpoint,json={'original_payment_id':tx.id})
    assert result.status_code==200,result.text
    assert result.json()['delivery_reconciliation']['status']=='linked_staff_reimbursement'
    assert result.json()['accepted_transaction_id'] is None and counts(db)==before
    tx.is_reversed=True;db.commit()
    assert preview_delivery(db,db.get(IntegrationReviewItem,item['id']))['status']=='staff_payment_discrepancy'


@pytest.mark.parametrize('condition',['wrong_beneficiary','personal_payment','partial','multiple','wrong_category'])
def test_staff_payment_exceptions_never_reimburse(db,condition):
    ref='STAFF-PAYMENT-A' if condition=='personal_payment' else 'ACTUAL-REIMBURSEMENT'
    tx=original(db,ref=ref,amount=100 if condition=='partial' else 125)
    tx.linked_record_type='staff_supply_purchase';tx.linked_record_id=1
    tx.counterparty_name='Wrong person' if condition=='wrong_beneficiary' else 'Synthetic staff'
    tx.category='Supplies' if condition=='wrong_category' else 'Staff reimbursement'
    if condition=='multiple':
        second=original(db,ref='SECOND-REIMBURSEMENT',amount=125)
        second.linked_record_type='staff_supply_purchase';second.linked_record_id=1
    db.commit()
    item=intake(db,staff_purchase())
    assert item['delivery_reconciliation']['status']=='staff_payment_discrepancy'
    assert item['delivery_reconciliation']['workbench']=='cash_ledger'
    before=counts(db)
    with pytest.raises(ValueError):
        accept_item(db,item['id'],IntegrationReviewDecision(original_payment_id=tx.id),'owner')
    db.rollback();assert counts(db)==before


def test_staff_existing_supplier_payable_source_link_not_new_liability(db):
    bill=Payable(source_type='staff_supply_purchase',source_id=2,supplier_name='Synthetic supplier',payable_type='supplier_bill',
                 gross_amount=125,amount_paid=0,balance_due=125,status='open',posted_at='2026-12-20')
    db.add(bill);db.commit()
    item=intake(db,staff_purchase(2,False))
    preview=item['delivery_reconciliation']
    assert preview['status']=='matched_staff_supplier_payable' and preview['existing_balance_due']=='125.00'
    before=counts(db)
    result=accept_item(db,item['id'],IntegrationReviewDecision(original_payable_id=bill.id),'owner')
    assert result['delivery_reconciliation']['status']=='linked_staff_supplier_payable'
    assert result['accepted_payable_id'] is None
    assert counts(db)==before
    bill.status='written_off';db.commit()
    assert preview_delivery(db,db.get(IntegrationReviewItem,item['id']))['status']=='staff_payable_discrepancy'


def test_unverified_existing_payable_or_partial_proposal_never_posts(db):
    bill=Payable(source_type='staff_supply_purchase',source_id=2,supplier_name='Synthetic supplier',payable_type='supplier_bill',
                 gross_amount=125,amount_paid=25,balance_due=100,status='partial',posted_at='2026-12-20')
    db.add(bill);db.commit()
    item=intake(db,staff_purchase(2,False))
    assert item['delivery_reconciliation']['status']=='staff_payable_discrepancy'
    assert item['delivery_reconciliation']['workbench']=='supplier_payables'
    before=counts(db)
    with pytest.raises(ValueError):
        accept_item(db,item['id'],IntegrationReviewDecision(original_payable_id=bill.id),'owner')
    db.rollback(); assert counts(db)==before


def supplemental(type,data,identity):
    event='procurement.staff_purchase.stock_received' if type=='staff_purchase_stock_posting' else 'procurement.expected_delivery.discrepancy_reviewed'
    return {'source_app':'inventory','source_event_id':uid(),'source_entity_type':type,'source_entity_id':identity,
            'source_revision':1,'amount':0,'currency':'PHP','financial_effect':'reference_only',
            'payload':{'event_type':event,'data':data},'proposed_links':{'target_type':type,'target_id':identity}}


def test_staff_stock_and_delivery_discrepancy_reference_original_private_sources(db):
    p=intake(db,staff_purchase())
    posting_id=uid()
    stock=intake(db,supplemental('staff_purchase_stock_posting',{'staff_purchase_stock_posting_id':posting_id,'operations_purchase_id':1,
           'original_owner_review_event_id':'staff-supply-purchase:1:owner-approved','source_paid':True,'source_amount':'125',
           'stock_document_id':uid(),'currency':'PHP','lines':[{'item_id':uid(),'accepted_quantity':'2','rejected_quantity':'0','unit_cost':'25'}]},posting_id))
    assert stock['delivery_reconciliation']['status']=='linked_staff_stock_reference'
    assert stock['delivery_reconciliation']['linked_review_id']==p['id']
    base=payload(); receipt=intake(db,base);rid=uid()
    data=base['payload']['data']
    report=intake(db,supplemental('expected_delivery_discrepancy_review',{'delivery_id':data['delivery_id'],'original_receipt_id':data['receipt_id'],
          'original_receipt_line_id':uid(),'review_id':rid,'action':'refund_reported','quantity':'1','stock_document_id':None,
          'refund_amount':'100','refund_reference':'ACTUAL-REFUND-TEST','evidence':'Synthetic owner proof','payment_mode':'prepaid',
          'original_payment_reference':data['payment_reference'],'currency':'PHP','reconciliation_status':'pending_accounting_refund_review'},rid))
    assert report['delivery_reconciliation']['status']=='pending_actual_refund_review'
    assert report['delivery_reconciliation']['linked_review_id']==receipt['id']
    assert report['delivery_reconciliation']['refund_reference']=='ACTUAL-REFUND-TEST'
    for item in (stock,report):
        with pytest.raises(ValueError):
            accept_item(db,item['id'],IntegrationReviewDecision(),'owner')
        db.rollback()
    assert counts(db)==[0,0,0,0,0]
    assert paginated_review_items(db,include_private_deliveries=False)['total']==0


def test_exact_followup_producer_payloads_private_nonposting(db):
    import json
    from pathlib import Path
    envelopes=json.loads((Path(__file__).parent/'fixtures'/'followup_producer_envelopes.json').read_text())
    before=counts(db)
    for envelope in envelopes:
        item=intake(db,envelope)
        assert item['financial_effect']=='reference_only' and not item['delivery_reconciliation']['can_link']
        assert item['delivery_reconciliation']['status'] in {'staff_stock_source_exception','delivery_discrepancy_source_exception'}
        assert intake(db,envelope)['id']==item['id']
    assert counts(db)==before
    assert paginated_review_items(db,include_private_deliveries=False)['total']==0


def test_refund_report_existing_record_and_duplicate_review_only(db):
    base=payload();receipt=intake(db,base)
    data=base['payload']['data']
    def refund(uid_):
        return supplemental('expected_delivery_discrepancy_review',{'delivery_id':data['delivery_id'],'original_receipt_id':data['receipt_id'],
          'original_receipt_line_id':uid(),'review_id':uid_,'action':'refund_reported','quantity':'1','stock_document_id':None,
          'refund_amount':'100','refund_reference':'ACTUAL-REFUND-TEST','evidence':'Synthetic refund proof','payment_mode':'prepaid',
          'original_payment_reference':data['payment_reference'],'currency':'PHP'},uid_)
    tx=original(db,ref='ACTUAL-REFUND-TEST',amount=100,direction='in')
    before=counts(db)
    report=intake(db,refund(uid()))
    assert report['delivery_reconciliation']['status']=='existing_refund_record_review'
    assert report['delivery_reconciliation']['existing_refund_transaction_id']==tx.id
    duplicate=intake(db,refund(uid()))
    assert duplicate['delivery_reconciliation']['status']=='duplicate_refund_reference'
    assert counts(db)==before
