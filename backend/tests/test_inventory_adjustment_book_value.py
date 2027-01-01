"""Financial corrections follow Inventory's recorded book-value transition, not estimates."""
from copy import deepcopy
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.integration_review import router
from app.core.settings import settings
from app.db.database import Base, get_db
from app.models.entities import AccountMappingRule, ChartAccount, IntegrationReviewItem, JournalEntry, JournalLine
from app.schemas.integration_review import IntegrationReviewCreate, IntegrationReviewDecision
from app.services.integration_review_service import accept_item
from app.services.inventory_integration_adapter import normalize_inventory_review_payload


def seed(db):
    for code, kind in [('INV', 'asset'), ('GAIN', 'income'), ('LOSS', 'expense'), ('OPEN', 'equity'), ('WASTE', 'expense')]:
        db.add(ChartAccount(code=code, name=code, account_type=kind, is_active=True))
    db.flush()
    for category, direction, debit, credit in [
        ('Inventory adjustment gain','in','INV','GAIN'),
        ('Inventory adjustment loss','out','LOSS','INV'),
        ('Inventory opening balance','in','INV','OPEN'),
        ('Inventory write-offs','out','WASTE','INV'),
    ]:
        db.add(AccountMappingRule(module_slug='inventory', category=category, direction=direction,
                                 debit_account_code=debit, credit_account_code=credit, priority=10, is_active=True))
    db.commit()


def line(quantity='5.0000', cost='100.0000', delta='320.00000000', reason='count_correction'):
    return {'item_id':'test-item','location_id':'test-location','quantity':quantity,
            'unit_cost':cost,'book_value_delta':delta,'reason':reason}


def envelope(lines, kind='adjustment'):
    # Shape of actual Inventory post_document -> accounting_envelope, from the
    # recorded negative-stock transition -3 at 40 -> +2 at 100.
    doc=f'fictional-{kind}'
    return IntegrationReviewCreate(
        source_app='inventory', source_event_id=f'event-{doc}', source_entity_type='stock_document',
        source_entity_id=doc, financial_effect='reference_only', amount=0,
        proposed_links={'target_type':'stock_document','target_id':doc},
        payload={'event_type':'inventory.stock_document.posted','aggregate_type':'stock_document',
                 'aggregate_id':doc,'data':{'document_id':doc,'document_number':'ADJ-0001',
                 'document_type':kind,'reference':None,'lines':lines}},
        idempotency_key=f'stock-document:{doc}',correlation_id=doc,
    )


@pytest.fixture
def db():
    engine=create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    maker=sessionmaker(bind=engine)
    with maker() as session:
        seed(session)
        yield session
    engine.dispose()


def test_gain_uses_real_book_transition(db):
    result=normalize_inventory_review_payload(db,envelope([line()]))
    assert result.amount==320
    assert result.proposed_links['gain_value']==320
    assert result.proposed_journal['lines'][0]['debit']==320


def test_mixed_categories_use_separate_exact_values(db):
    result=normalize_inventory_review_payload(db,envelope([
        line(),line('-1','40','-40'),line('2','80','160','opening_balance'),
    ]))
    assert result.amount==520
    assert result.proposed_links['gain_value']==320
    assert result.proposed_links['loss_value']==40
    assert result.proposed_links['opening_balance_value']==160


def test_round_each_category_after_accumulating_exact_movements(db):
    result=normalize_inventory_review_payload(db,envelope([
        line('1','0.004','0.004'),line('1','0.004','0.004'),
    ]))
    assert result.amount==0.01
    assert result.proposed_links['valuation_basis']=='recorded_book_value_delta'
    assert result.proposed_links['gain_value']==0.01


@pytest.mark.parametrize('field,value',[
    ('book_value_delta',None),('book_value_delta',''),('book_value_delta','NaN'),
    ('book_value_delta','Infinity'),('book_value_delta','0'),('book_value_delta','-320'),
    ('unit_cost','0'),('unit_cost',None),('unit_cost','-10'),('unit_cost','not priced'),
    ('quantity','NaN'),('quantity','garbage'),('quantity','0'),
])
def test_incomplete_or_inconsistent_line_holds_whole_document(db,field,value):
    bad=line('1','10','10')
    bad[field]=value
    with pytest.raises(ValueError,match='Inventory stock valuation'):
        normalize_inventory_review_payload(db,envelope([line(),bad]))


def test_old_event_without_book_delta_not_inferred(db):
    legacy=line()
    legacy.pop('book_value_delta')
    with pytest.raises(ValueError,match='Inventory stock valuation'):
        normalize_inventory_review_payload(db,envelope([legacy]))


def test_transfer_only_posts_variance_not_ordinary_receipt(db):
    transfer=[line('4','20','80','transfer receipt'),line('-1','20','-20','transfer variance: damaged')]
    result=normalize_inventory_review_payload(db,envelope(transfer,'transfer_receipt'))
    assert result.amount==20
    assert result.proposed_links['loss_value']==20
    only_receipt=envelope(transfer[:1],'transfer_receipt')
    assert normalize_inventory_review_payload(db,only_receipt) is only_receipt


def test_authenticated_intake_then_review_posts_actual_book_value(tmp_path, monkeypatch):
    engine=create_engine(f'sqlite:///{tmp_path / "stock-value.sqlite"}',connect_args={'check_same_thread':False})
    Base.metadata.create_all(engine)
    maker=sessionmaker(bind=engine)
    with maker() as session:
        seed(session)
    def isolated_db():
        with maker() as session:
            yield session
    app=FastAPI()
    app.include_router(router,prefix='/api/integration-review')
    app.dependency_overrides[get_db]=isolated_db
    key='fictional-stock-value-test-only-key-1234567890'
    monkeypatch.setattr(settings,'environment','production')
    monkeypatch.setattr(settings,'integration_api_key',key)
    headers={'X-Integration-Api-Key':key}
    endpoint='/api/integration-review/service-intake'
    raw=envelope([line()]).model_dump(mode='json')
    bad=deepcopy(raw)
    bad['source_event_id']='missing-cost-event'
    bad['idempotency_key']='missing-cost-event'
    bad['payload']['data']['lines'].append(line('2','0','0'))
    try:
        with TestClient(app) as client:
            assert client.post(endpoint,json=raw).status_code==401
            assert client.post(endpoint,json=bad,headers=headers).status_code==400
            response=client.post(endpoint,json=raw,headers=headers)
            assert response.status_code==200
            assert response.json()['amount']==320
            assert client.post(endpoint,json=raw,headers=headers).json()['id']==response.json()['id']
        with maker() as session:
            assert session.query(IntegrationReviewItem).count()==1
            assert session.query(JournalEntry).count()==0
            accept_item(session,response.json()['id'],IntegrationReviewDecision(transaction_date='2027-01-01'),'fictional-independent-reviewer')
            assert session.query(JournalEntry).count()==1
            rows=session.query(JournalLine).all()
            assert sum(Decimal(str(row.debit)) for row in rows)==sum(Decimal(str(row.credit)) for row in rows)==Decimal('320')
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
