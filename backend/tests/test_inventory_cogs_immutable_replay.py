"""Inventory's immutable POS valuation event cannot acknowledge a changed cost."""
from copy import deepcopy
from decimal import Decimal

import pytest

from app.models.entities import ChartAccount, IntegrationReviewItem, JournalEntry, JournalLine
from app.schemas.integration_review import IntegrationReviewDecision
from app.services.integration_review_service import accept_item, create_review_item
from app.services.inventory_integration_adapter import normalize_inventory_review_payload
from test_inventory_pos_cogs_integration import make_session, pos_event, seed_cogs_mapping


@pytest.fixture
def db():
    session = make_session()
    seed_cogs_mapping(session)
    try:
        yield session
    finally:
        session.close()
        session.get_bind().dispose()


def submit(db, event):
    return create_review_item(db, normalize_inventory_review_payload(db, event))


@pytest.mark.parametrize('kind', ['inventory.pos_sale_consumed', 'inventory.pos_sale_reversed'])
def test_immutable_cost_replay_before_and_after_posting(db, kind):
    original = pos_event(kind)
    first = submit(db, original)
    assert submit(db, original)['id'] == first['id']
    assert db.query(JournalEntry).count() == 0
    changed = deepcopy(original)
    changed.payload['data']['total_cost'] = '21.00'
    with pytest.raises(ValueError, match='cost evidence changed'):
        submit(db, changed)
    accepted = accept_item(db, first['id'], IntegrationReviewDecision(transaction_date='2026-12-31'), 'fictional-reviewer')
    assert submit(db, original)['accepted_journal_entry_id'] == accepted['accepted_journal_entry_id']
    with pytest.raises(ValueError, match='cost evidence changed'):
        submit(db, changed)
    assert db.query(IntegrationReviewItem).count() == db.query(JournalEntry).count() == 1
    lines = db.query(JournalLine).all()
    assert sum(Decimal(str(x.debit)) for x in lines) == sum(Decimal(str(x.credit)) for x in lines) == Decimal('20')


@pytest.mark.parametrize('field,value', [
    ('source_event_id', 'unrelated-event'), ('source_entity_id', 'different-pos-record'),
    ('source_entity_type', 'different-kind'), ('source_revision', 2),
    ('currency', 'USD'), ('correlation_id', 'other-sale'),
])
def test_same_key_changed_identity_held(db, field, value):
    original = pos_event()
    first = submit(db, original)
    changed = original.model_copy(update={field: value})
    with pytest.raises(ValueError, match='cost evidence changed'):
        submit(db, changed)
    assert submit(db, original)['id'] == first['id']
    assert db.query(IntegrationReviewItem).count() == 1
    assert db.query(JournalEntry).count() == 0


def test_same_event_different_key_or_revision_held(db):
    original = pos_event()
    first = submit(db, original)
    for revision in (1, 2):
        changed = original.model_copy(update={'idempotency_key': f'alternate-key-{revision}', 'source_revision': revision})
        with pytest.raises(ValueError, match='cost source already exists'):
            submit(db, changed)
    assert submit(db, original)['id'] == first['id']
    assert db.query(IntegrationReviewItem).count() == 1


def test_new_event_cannot_invent_higher_revision(db):
    with pytest.raises(ValueError, match='immutable at revision 1'):
        submit(db, pos_event().model_copy(update={'source_revision': 2}))
    assert db.query(IntegrationReviewItem).count() == 0


def test_changed_document_and_same_amount_line_change_held(db):
    original = pos_event()
    first = submit(db, original)
    for field, value in [('stock_document_id', 'changed-document'), ('lines', [{'external_product_id': 'OTHER', 'quantity': '1', 'cost': '20.00'}])]:
        changed = deepcopy(original)
        changed.payload['data'][field] = value
        with pytest.raises(ValueError, match='cost evidence changed'):
            submit(db, changed)
    assert submit(db, original)['id'] == first['id']


def test_generic_event_cannot_reuse_cogs_key_or_source(db):
    original = pos_event()
    first = submit(db, original)
    changed = original.model_copy(update={'payload': {'event_type': 'inventory.master_data.snapshot'}})
    with pytest.raises(ValueError, match='cost evidence changed'):
        submit(db, changed)
    changed = changed.model_copy(update={'idempotency_key': 'generic-alias', 'source_revision': 2})
    with pytest.raises(ValueError, match='cost source already exists'):
        submit(db, changed)
    assert submit(db, original)['id'] == first['id']
    assert db.query(IntegrationReviewItem).count() == 1


def test_distinct_original_and_reversal_not_conflated(db):
    assert submit(db, pos_event())['id'] != submit(db, pos_event('inventory.pos_sale_reversed'))['id']
    assert db.query(IntegrationReviewItem).count() == 2


def test_mapping_change_does_not_rewrite_original_proposal(db):
    original = pos_event()
    first = submit(db, original)
    db.add(ChartAccount(code='5101-COGS', name='New COGS account', account_type='expense', is_active=True))
    db.flush()
    from app.models.entities import AccountMappingRule
    rule = db.query(AccountMappingRule).one()
    rule.debit_account_code = '5101-COGS'
    db.commit()
    replay = submit(db, original)
    assert replay['id'] == first['id']
    assert replay['proposed_journal'] == first['proposed_journal']


def test_service_intake_never_acknowledges_changed_cost(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.api.integration_review import router
    from app.core.settings import settings
    from app.db.database import Base, get_db

    engine = create_engine(f'sqlite:///{tmp_path / "fictional-cogs.sqlite"}', connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)
    with maker() as session:
        seed_cogs_mapping(session)
    def isolated_db():
        with maker() as session:
            yield session
    app = FastAPI()
    app.include_router(router, prefix='/api/integration-review')
    app.dependency_overrides[get_db] = isolated_db
    key = 'fictional-cogs-test-only-secret-0123456789'
    monkeypatch.setattr(settings, 'environment', 'production')
    monkeypatch.setattr(settings, 'integration_api_key', key)
    endpoint = '/api/integration-review/service-intake'
    raw = pos_event().model_dump(mode='json')
    altered = deepcopy(raw)
    altered['payload']['data']['total_cost'] = '21.00'
    try:
        with TestClient(app) as client:
            assert client.post(endpoint, json=raw).status_code == 401
            headers = {'X-Integration-Api-Key': key}
            first = client.post(endpoint, json=raw, headers=headers)
            assert first.status_code == 200
            replay = client.post(endpoint, json=raw, headers=headers)
            assert replay.status_code == 200 and replay.json()['id'] == first.json()['id']
            assert client.post(endpoint, json=altered, headers=headers).status_code == 400
            with maker() as session:
                assert session.query(IntegrationReviewItem).count() == 1
                assert session.query(JournalEntry).count() == 0
                accepted = accept_item(session, first.json()['id'], IntegrationReviewDecision(transaction_date='2026-12-31'), 'fictional-reviewer')
                assert accepted['accepted_journal_entry_id']
            assert client.post(endpoint, json=altered, headers=headers).status_code == 400
            with maker() as session:
                assert session.query(IntegrationReviewItem).count() == session.query(JournalEntry).count() == 1
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
