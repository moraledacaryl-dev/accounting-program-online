import copy,json
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app.api.integration_review import router
from app.core.settings import settings
from app.db.database import Base,get_db
from app.models.entities import IntegrationReviewItem,MoneyTransaction,JournalEntry,Payable

SHARED='shared-integration-test-key-not-production'
SCOPED='staff-purchase-only-test-key-not-production'
URL='/review/service-intake/staff-purchases'
GENERAL='/review/service-intake'

@pytest.fixture
def context(monkeypatch):
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        monkeypatch.setattr(settings,'environment','production')
        monkeypatch.setattr(settings,'integration_api_key',SHARED)
        monkeypatch.setattr(settings,'accounting_staff_purchase_key',SCOPED)
        app=FastAPI();app.include_router(router,prefix='/review');app.dependency_overrides[get_db]=lambda:db
        data=json.loads((Path(__file__).parent/'fixtures'/'staff_purchase_producer_envelopes.json').read_text())[0]
        yield TestClient(app),db,data
    engine.dispose()

def test_only_dedicated_key_accepts_exact_actual_ops_envelope(context):
    client,db,payload=context
    assert client.post(URL,json=payload).status_code==401
    assert client.post(URL,json=payload,headers={'X-Integration-Api-Key':SHARED}).status_code==401
    assert client.post(URL,json=payload,headers={'X-Staff-Purchase-Api-Key':SHARED}).status_code==401
    assert client.post(GENERAL,json=payload,headers={'X-Integration-Api-Key':SHARED}).status_code==403
    assert client.post(GENERAL,json=payload,headers={'X-Integration-Api-Key':SCOPED}).status_code==401
    assert client.get('/review/service-status',params={'source_event_id':'synthetic'},headers={'X-Integration-Api-Key':SCOPED}).status_code==401
    assert db.query(IntegrationReviewItem).count()==0
    one=client.post(URL,json=payload,headers={'X-Staff-Purchase-Api-Key':SCOPED})
    two=client.post(URL,json=payload,headers={'X-Staff-Purchase-Api-Key':SCOPED})
    assert one.status_code==two.status_code==200
    assert one.json()['id']==two.json()['id']
    assert one.json()['status']=='ready_for_review'
    assert set(one.json())=={'id','status','source_event_id','idempotency_key'}
    assert db.query(IntegrationReviewItem).count()==1
    assert db.query(MoneyTransaction).count()==db.query(JournalEntry).count()==db.query(Payable).count()==0

@pytest.mark.parametrize('bad',['','short','CHANGE_ME_DEDICATED_32_CHARACTER_KEY',SHARED])
def test_unconfigured_placeholder_or_shared_key_fails_closed_even_development(context,monkeypatch,bad):
    client,db,payload=context
    monkeypatch.setattr(settings,'environment','development')
    monkeypatch.setattr(settings,'accounting_staff_purchase_key',bad)
    assert client.post(URL,json=payload,headers={'X-Staff-Purchase-Api-Key':bad}).status_code==503
    assert db.query(IntegrationReviewItem).count()==0
    # Existing general contract still authenticates when misconfigured equal; no staff grant.
    assert client.post(GENERAL,json=payload,headers={'X-Integration-Api-Key':SHARED}).status_code==403

@pytest.mark.parametrize('field,value',[('source_app','inventory'),('source_entity_type','expected_delivery_receipt'),
    ('financial_effect','payable'),('amount',109),('proposed_account_id',1),('proposed_journal',{})])
def test_scoped_credential_forbidden_outside_exact_nonposting_contract(context,field,value):
    client,db,payload=context;payload=copy.deepcopy(payload);payload[field]=value
    assert client.post(URL,json=payload,headers={'X-Staff-Purchase-Api-Key':SCOPED}).status_code==403
    assert db.query(IntegrationReviewItem).count()==0

def test_scoped_credential_denies_other_event_general_key_keeps_inventory_contract(context):
    client,db,payload=context
    inventory=json.loads((Path(__file__).parent/'fixtures'/'expected_delivery_producer_envelopes.json').read_text())[2]
    assert client.post(URL,json=inventory,headers={'X-Staff-Purchase-Api-Key':SCOPED}).status_code==403
    followups=json.loads((Path(__file__).parent/'fixtures'/'followup_producer_envelopes.json').read_text())
    stock=next(row for row in followups if row['source_entity_type']=='staff_purchase_stock_posting')
    assert client.post(URL,json=stock,headers={'X-Staff-Purchase-Api-Key':SCOPED}).status_code==403
    assert client.post(GENERAL,json=inventory,headers={'X-Integration-Api-Key':SHARED}).status_code==200
    assert client.get('/review/service-status',params={'source_event_id':'synthetic'},headers={'X-Integration-Api-Key':SHARED}).status_code==404

def test_dedicated_credential_cannot_bypass_legacy_development_general_placeholder(context,monkeypatch):
    client,db,payload=context
    monkeypatch.setattr(settings,'environment','development')
    monkeypatch.setattr(settings,'integration_api_key','')
    monkeypatch.setattr(settings,'integration_secret','change-me-shared-secret-later')
    assert client.post(GENERAL,json=payload,headers={'X-Integration-Api-Key':SCOPED}).status_code==401
    assert client.post(URL,json=payload,headers={'X-Staff-Purchase-Api-Key':SCOPED}).status_code==200
