"""The exact POS wire shape reaches real routed Accounting review without posting."""
import copy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import api_router
from app.api.deps import get_current_user
from app.core.settings import settings
from app.db.database import Base, get_db
from app.models.entities import IntegrationReviewItem, JournalEntry, MoneyTransaction, Receivable, User


ROUTE = '/api/integrations/pos-review/room-charge'


def wire(reversed=False):
    # Exact output asserted by POS test_room_charge_review_delivery on the
    # sender. No legacy route or mocked review service involved on this side.
    return {
        'source_type': 'pos_room_charge_reversal' if reversed else 'pos_room_charge',
        'source_id': 56 if reversed else 55,
        'counterparty_name': 'Fictional Guest',
        'receivable_type': 'guest_balance',
        'transaction_date': '2026-07-16',
        'gross_amount': -780 if reversed else 780,
        'external_source': 'dedicated_pos_cloud',
        'external_id': 'room-charge:00000000-0000-4000-8000-000000000056' if reversed else 'room-charge:00000000-0000-4000-8000-000000000055',
        'posting_uuid': '00000000-0000-4000-8000-000000000056' if reversed else '00000000-0000-4000-8000-000000000055',
        'order_no': 'FICT-ROOM-100',
        'room_number': 'FICT-A',
        'service_type': 'restaurant',
        'reverses_source_type': 'pos_room_charge' if reversed else None,
        'reverses_source_id': 55 if reversed else None,
    }


@pytest.fixture
def review_api():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(api_router, prefix='/api')

    def db_override():
        with Session(engine) as db:
            yield db

    # Only the isolated test authentication dependency is supplied. The actual
    # integration-only guard, router, review service, audit and database run.
    app.dependency_overrides[get_db] = db_override
    app.dependency_overrides[get_current_user] = lambda: User(username=settings.integration_username)
    with TestClient(app) as client:
        yield client, engine, app
    engine.dispose()


def post(client, data):
    response = client.post(ROUTE, json=data)
    assert response.status_code == 200, response.text
    return response.json()


def assert_unposted(engine, receipt_count):
    with Session(engine) as db:
        for model in (MoneyTransaction, Receivable, JournalEntry):
            assert db.scalar(select(func.count()).select_from(model)) == 0
        assert db.scalar(select(func.count()).select_from(IntegrationReviewItem)) == receipt_count
        rows = db.scalars(select(IntegrationReviewItem)).all()
        for row in rows:
            assert row.status == 'ready_for_review'
            assert row.accepted_receivable_id is None
            assert row.accepted_transaction_id is None
            assert row.accepted_journal_entry_id is None


def test_actual_original_and_reversal_replay_review_only(review_api):
    client, engine, _ = review_api
    original_data, reversal_data = wire(), wire(True)
    original = post(client, original_data)
    assert original['status'] == 'ready_for_review'
    assert original['source_entity_id'] == '55' and original['financial_effect'] == 'receivable'
    assert original['idempotency_key'] == 'pos:room_charge:' + original_data['external_id']
    assert original['amount'] == 780 and original['payload'] == original_data
    assert post(client, original_data)['id'] == original['id']

    reversal = post(client, reversal_data)
    assert reversal['id'] != original['id'] and reversal['status'] == 'ready_for_review'
    assert reversal['financial_effect'] == 'reference_only' and reversal['amount'] == 780
    assert reversal['idempotency_key'] == 'pos:room_charge:' + reversal_data['external_id']
    assert reversal['payload'] == reversal_data
    links = reversal['proposed_links']
    assert links['target_type'] == 'pos_room_charge_reversal'
    assert links['reversal_review_only'] and links['requires_original_charge_evidence']
    assert links['reverses_source_type'] == 'pos_room_charge' and links['reverses_source_id'] == 55
    assert post(client, reversal_data)['id'] == reversal['id']
    assert_unposted(engine, 2)


@pytest.mark.parametrize('reversed, change', [
    (False, {'gross_amount': 781}),
    (False, {'source_id': 155}),
    (False, {'room_number': 'FICT-B'}),
    (True, {'reverses_source_id': 88}),
    (True, {'gross_amount': -700}),
])
def test_changed_evidence_cannot_acknowledge_existing_idempotency_identity(review_api, reversed, change):
    client, engine, _ = review_api
    original = wire(reversed)
    first = post(client, original)
    changed = copy.deepcopy(original)
    changed.update(change)
    response = client.post(ROUTE, json=changed)
    assert response.status_code == 400
    assert 'room-charge evidence changed' in response.json()['detail']
    again = post(client, original)
    assert again['id'] == first['id'] and again['payload'] == original
    assert_unposted(engine, 1)


def test_legacy_sender_id_fallback_replays_without_financial_post(review_api):
    client, engine, _ = review_api
    original = wire()
    original.update(posting_uuid=None, external_id='room-charge:55')
    item = post(client, original)
    assert item['idempotency_key'] == 'pos:room_charge:room-charge:55'
    assert post(client, original)['id'] == item['id']
    assert_unposted(engine, 1)


def test_non_integration_actor_and_invalid_reversal_sign_denied(review_api):
    client, engine, app = review_api
    app.dependency_overrides[get_current_user] = lambda: User(username='fictional-frontdesk')
    assert client.post(ROUTE, json=wire()).status_code == 403
    app.dependency_overrides[get_current_user] = lambda: User(username=settings.integration_username)
    invalid = wire(True)
    invalid['gross_amount'] = 780
    assert client.post(ROUTE, json=invalid).status_code == 422
    assert_unposted(engine, 0)
