"""Synthetic role-shift tests: no production, no real employee or payroll records."""
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
import pytest

from app.api import deps,integration_review,integrations_payroll,dashboard
from app.db.database import Base,get_db
from app.models.entities import IntegrationReceipt,IntegrationReviewItem,FinancialAccount,Payable,MoneyTransaction,ExternalEmployeeReference,JournalEntry
from app.schemas.integration_review import IntegrationReviewCreate
from app.services.integration_review_service import create_review_item,actionable_review_count

@pytest.fixture
def setup(monkeypatch):
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        actor=SimpleNamespace(username='synthetic-cashier',id=1,role='cashier',permissions={'review_inbox.view','cashflow.view','cashflow.money_in','dashboard.view','approvals.view','integrations.view','review_inbox.act'})
        app=FastAPI()
        app.include_router(integration_review.router,prefix='/review')
        app.include_router(integrations_payroll.router,prefix='/legacy')
        app.include_router(dashboard.router,prefix='/dashboard')
        app.dependency_overrides[get_db]=lambda:db
        app.dependency_overrides[deps.get_current_user]=lambda:actor
        app.dependency_overrides[integrations_payroll.require_integration_key]=lambda:None
        monkeypatch.setattr(deps,'get_user_permission_keys',lambda _db,user:user.permissions)
        with TestClient(app) as client: yield db,actor,client
    engine.dispose()

def item(db,source,event,effect='reference_only',amount=0,links=None):
    return create_review_item(db,IntegrationReviewCreate(source_app=source,source_event_id=event,source_entity_type='Payroll Run' if source=='staff' else 'POSOrder',source_entity_id='321',source_revision=1,financial_effect=effect,amount=amount,currency='PHP',proposed_links=links or {'target_type':'source','target_id':'321'},payload={'synthetic_employee':'private-salary-evidence'} if source=='staff' else {'note':'ordinary POS payment'}))

def envelope(typ,ext,body):
    return {'external_source':'hidden_oasis_staff_payroll','external_id':ext,'event_type':typ,'source_record_type':'Payroll Run','source_record_id':1,'generated_at':'2026-12-24T00:00:00','schema_version':'2026-06-v1','payload':body}

def test_cashier_can_review_pos_but_cannot_discover_staff_financial_rows(setup):
    db,actor,client=setup
    staff=item(db,'staff','payroll:321:Approved','payable',100,{'supplier_name':'Employees','payable_type':'payroll'})
    pos=item(db,'pos','pos:999','cash_in',250,{'category':'Restaurant','counterparty_name':'Guest'})
    assert [r['id'] for r in client.get('/review').json()]==[pos['id']]
    assert client.get('/review/page').json()['total']==1
    assert client.get('/review/page?source_app=staff').json()['total']==0
    assert client.get('/review/page?q=private-salary-evidence').json()['total']==0
    assert client.get('/review/summary').json()['total']==1
    assert 'staff' not in client.get('/review/summary').json()['by_source']
    assert actionable_review_count(db,include_private_deliveries=False)==1
    assert client.get('/dashboard/summary').json()['pending_review']==1
    assert client.get('/review/'+str(pos['id'])).status_code==200
    for endpoint in ('','/accept','/reject','/retry'):
        method='GET' if not endpoint else 'POST'
        response=client.request(method,'/review/'+str(staff['id'])+endpoint,json={'reason':'synthetic denial'} if endpoint else None)
        assert response.status_code in {403,404},response.text
    # Even accepted historical payroll rows remain invisible to linkage audit.
    db.get(IntegrationReviewItem,staff['id']).status='accepted'; db.commit()
    assert client.get('/review/accepted-linkage-audit?source_app=staff').json()['total_accepted']==0
    actor.role='accounting_admin'; actor.permissions.add('integrations.manage')
    assert client.get('/review/'+str(staff['id'])).status_code==200
    # On finance login the private pending item count becomes visible again.
    db.get(IntegrationReviewItem,staff['id']).status='ready_for_review'; db.commit()
    assert client.get('/dashboard/summary').json()['pending_review']==2
    db.get(IntegrationReviewItem,staff['id']).status='accepted'; db.commit()
    assert client.get('/review/page?source_app=staff').json()['total']==1
    assert client.get('/review/accepted-linkage-audit?source_app=staff').json()['total_accepted']==1

def test_authorized_canonical_payroll_payment_still_settles_once(setup):
    db,actor,client=setup; actor.role='accounting_admin'; actor.permissions.add('integrations.manage')
    account=FinancialAccount(name='Practice GCash',code='SYNTH-GCASH',account_type='ewallet',currency='PHP',opening_balance=1000,current_balance=1000)
    db.add(account);db.commit()
    approved=item(db,'staff','payroll:321:Approved','payable',100,{'supplier_name':'Employees','payable_type':'payroll'})
    paid=item(db,'staff','payroll:321:Paid','cash_out',100,{'category':'Payroll','subcategory':'Net Pay','payment_method':'gcash','counterparty_name':'Employees'})
    response=client.post('/review/'+str(paid['id'])+'/accept',json={'account_id':account.id,'transaction_date':'2026-12-24','actual_amount_paid':100})
    assert response.status_code==200,response.text
    assert response.json()['accepted_transaction_id']
    replay=client.post('/review/'+str(paid['id'])+'/accept',json={'account_id':account.id,'transaction_date':'2026-12-24','actual_amount_paid':100})
    assert replay.status_code==200 and replay.json()['accepted_transaction_id']==response.json()['accepted_transaction_id']
    assert db.query(MoneyTransaction).count()==1
    assert db.query(Payable).count()==1
    assert db.query(Payable).one().balance_due==0
    # Canonical Staff settlement is actual cash + payable, not proof of a GL journal.
    assert db.query(JournalEntry).count()==0
    assert db.query(MoneyTransaction).one().journal_entry_id is None
    assert db.get(IntegrationReviewItem,approved['id']).status=='accepted'

def test_legacy_historical_reads_finance_only_mutations_retired_employee_sync_unchanged(setup):
    db,actor,client=setup
    old=integrations_payroll.store_receipt(db,envelope('payroll.run.paid','legacy-fixture',{'totals':{'gross_pay':100,'net_pay':100},'items':[{'salary':'private-salary-evidence'}]}),{'payroll.run.paid'})
    rid=old['receipt_id']; initial=db.get(IntegrationReceipt,rid).status
    assert client.get('/legacy/receipts').status_code==403
    assert client.get('/legacy/receipts/'+str(rid)).status_code==403
    assert client.post('/legacy/receipts/'+str(rid)+'/post?confirm=true').status_code==403
    actor.role='owner'; actor.permissions={'*'}
    assert client.get('/legacy/receipts/'+str(rid)).status_code==200
    for path in [f'/receipts/{rid}/approve',f'/receipts/{rid}/post?confirm=true',f'/receipts/{rid}/reject?reason=bad',f'/review-queue/{rid}/status?status=Posted']:
        assert client.post('/legacy'+path).status_code==410
    db.refresh(db.get(IntegrationReceipt,rid))
    assert db.get(IntegrationReceipt,rid).status==initial
    assert db.query(MoneyTransaction).count()==0 and db.query(Payable).count()==0
    synced=client.post('/legacy/employees',json=envelope('employee.sync','employee-fixture',{'employees':[{'employee_code':'DEMO-1','display_name':'Fictional','hourly_rate':999}]}))
    assert synced.status_code==200,synced.text
    assert db.query(ExternalEmployeeReference).count()==1
    assert not hasattr(db.query(ExternalEmployeeReference).one(),'hourly_rate')
