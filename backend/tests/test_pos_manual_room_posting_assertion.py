"""Actual authenticated Accounting room-charge route, synthetic mirror and review."""
import copy
import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import api_router, integration_review
from app.api.deps import get_current_user
from app.core.settings import settings
from app.db.database import Base, get_db
from app.models.entities import (
    Beds24BookingMap, Booking, IntegrationReviewItem, JournalEntry, MoneyTransaction, Receivable, User,
)
from app.schemas.integration_review import IntegrationReviewCreate, IntegrationReviewDecision
from app.services import beds24_sync_service as sync, pos_manual_room_posting_assertion as assertion
from app.services.beds24_service import DEFAULT_BEDS24_SETTINGS
from app.services.integration_review_service import accept_item, create_review_item, list_review_items
from app.services.pos_booking_provider_identity import add_pos_provider_identities

ROUTE = '/api/integrations/pos-review/room-charge'
DAY = '2026-07-16'
DEPARTURE = '2026-07-18'
PROPERTY = '909001'
BOOKING = '4242001'
UUID = '00000000-0000-4000-8000-000000000055'


def original():
    return {'source_type': 'pos_room_charge', 'source_id': 55, 'counterparty_name': 'Fictional Guest',
        'receivable_type': 'guest_balance', 'transaction_date': DAY, 'gross_amount': 100,
        'external_source': 'dedicated_pos_cloud', 'external_id': 'room-charge:' + UUID,
        'posting_uuid': UUID, 'order_no': 'FICT-ROOM-100', 'room_number': 'FICT-A',
        'service_type': 'restaurant', 'reverses_source_type': None, 'reverses_source_id': None}


@pytest.fixture
def ctx(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setenv('ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID', PROPERTY)
    monkeypatch.setattr(sync, 'load_beds24_settings', lambda _db: {
        **DEFAULT_BEDS24_SETTINGS, 'auto_create_guest': False, 'auto_link_channel': False,
        'auto_create_folio_mirror': False, 'auto_create_receivable_mirror': False,
    })
    provider = {'id': BOOKING, 'propertyId': PROPERTY, 'arrival': DAY, 'departure': DEPARTURE,
        'status': 'confirmed', 'guestName': 'Fictional Guest', 'roomName': 'FICT-A'}
    monkeypatch.setattr(sync, 'fetch_beds24_bookings', lambda *_a, **_kw: ([provider], {}, {}))
    with Session(engine) as db:
        rec = sync.sync_booking_by_id(db, BOOKING)
        local = db.get(Booking, rec['local_booking_id'])
        identity = add_pos_provider_identities(db, [{
            'id': local.id, 'external_source': local.external_source, 'external_booking_id': local.external_booking_id,
            'check_in': local.check_in, 'check_out': local.check_out, 'status': local.status,
        }])[0]['provider_identity']
        assert identity['state'] == 'mirrored_identity'
    app = FastAPI()
    app.include_router(api_router, prefix='/api')

    def override_db():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: User(username=settings.integration_username)
    with TestClient(app) as client:
        yield client, engine, identity, app
    engine.dispose()


def data(identity, ref='FICT-PMS-55'):
    normalized = ''.join(c for c in ref.upper() if c.isalnum())
    return {
        'version': 1, 'event_type': assertion.EVENT, 'assertion_state': 'unverified_manual_reference',
        'external_id': 'manual-room-charge:' + hashlib.sha256(normalized.encode()).hexdigest(),
        'original_external_id': 'room-charge:' + UUID,
        'original_posting_id': 55, 'posting_uuid': UUID, 'order_no': 'FICT-ROOM-100',
        'service_date': DAY, 'gross_centavos': 10000, 'booking_snapshot_id': 72,
        'provider_identity': copy.deepcopy(identity), 'initial_mirrored_at': identity['mirrored_at'],
        'user_entered_reference': ref, 'actor_user_id': 11, 'actor_username': 'fictional-reception',
        'asserted_at': datetime.now(timezone.utc).isoformat(),
    }


def post(client, body):
    result = client.post(ROUTE, json=body)
    assert result.status_code == 200, result.text
    return result.json()


def no_ledger(engine):
    with Session(engine) as db:
        for model in (Receivable, MoneyTransaction, JournalEntry):
            assert db.scalar(select(func.count()).select_from(model)) == 0


def test_actual_route_retains_distinct_private_reference_review_and_exact_replay(ctx, monkeypatch):
    client, engine, identity, _ = ctx
    receipt = post(client, original())
    assert receipt['financial_effect'] == 'receivable' and receipt['status'] == 'ready_for_review'
    payload = data(identity)
    second = post(client, payload)
    assert second['status'] == 'ready_for_review' and second['financial_effect'] == 'reference_only'
    assert second['id'] != receipt['id'] and second['provider_posting_state'] == 'unverified'
    assert set(second) == {'id', 'status', 'source_event_id', 'idempotency_key', 'financial_effect', 'provider_posting_state'}
    assert post(client, payload) == second
    with Session(engine) as db:
        stored = db.get(IntegrationReviewItem, second['id'])
        assert stored.amount == 0 and stored.proposed_account_id is None
        assert stored.accepted_receivable_id is None and stored.accepted_transaction_id is None
        assert len(list_review_items(db, include_private_deliveries=False)) == 1
        assert len(list_review_items(db, include_private_deliveries=True)) == 2
        monkeypatch.setattr(integration_review.deps, 'get_user_permission_keys', lambda *_a: {'review_inbox.view'})
        with pytest.raises(HTTPException) as denied:
            integration_review._require_delivery_access(db, User(role='staff'), second['id'])
        assert denied.value.status_code == 404
        with pytest.raises(ValueError, match='remains unverified'):
            accept_item(db, second['id'], IntegrationReviewDecision(transaction_date=DAY), 'fictional-owner')
        db.rollback()
        # A generic machine/review intake must not reserve or read the
        # restricted assertion kind/key, even with valid JSON.
        generic = IntegrationReviewCreate(source_app='pos', source_event_id=second['source_event_id'],
            source_entity_type=assertion.KIND, financial_effect='reference_only', amount=0,
            payload=payload, idempotency_key=second['idempotency_key'])
        with pytest.raises(ValueError, match='authenticated review-only POS adapter'):
            create_review_item(db, generic)
    no_ledger(engine)


@pytest.mark.parametrize('kind', ['actor', 'amount', 'property', 'original_id', 'booking_snapshot', 'reference'])
def test_changed_assertion_identity_rejected_after_original_receipt(ctx, kind):
    client, engine, identity, _ = ctx
    post(client, original())
    retained = data(identity)
    first = post(client, retained)
    altered = copy.deepcopy(retained)
    if kind == 'actor':
        altered['actor_user_id'] = 99
    elif kind == 'amount':
        altered['gross_centavos'] += 1
    elif kind == 'property':
        altered['provider_identity']['property_id'] = '909002'
    elif kind == 'original_id':
        altered['original_posting_id'] = 99
    elif kind == 'booking_snapshot':
        altered['booking_snapshot_id'] = 99
    elif kind == 'reference':
        altered['user_entered_reference'] = 'fict.pms/55'  # same normalized key, changed evidence
    assert client.post(ROUTE, json=altered).status_code in {400, 409, 422}
    assert post(client, retained) == first
    no_ledger(engine)


def test_duplicate_posting_and_reversal_review_are_held(ctx):
    client, engine, identity, _ = ctx
    post(client, original())
    assert post(client, data(identity))['status'] == 'ready_for_review'
    assert client.post(ROUTE, json=data(identity, 'SECOND-MANUAL-REF')).status_code == 409
    # Separate original with a genuine reference-only reversal receipt.
    another = original()
    another.update(source_id=57, posting_uuid='fictional-other-uuid',
                   external_id='room-charge:fictional-other-uuid', order_no='FICT-ROOM-200')
    post(client, another)
    cross_reference = data(identity)
    cross_reference.update(original_posting_id=57, posting_uuid=another['posting_uuid'],
                           original_external_id=another['external_id'], order_no=another['order_no'])
    assert client.post(ROUTE, json=cross_reference).status_code == 409
    reversal = copy.deepcopy(another)
    reversal.update(source_id=58, posting_uuid='fictional-reversal-uuid', external_id='room-charge:fictional-reversal-uuid',
                    gross_amount=-100, source_type='pos_room_charge_reversal',
                    reverses_source_type='pos_room_charge', reverses_source_id=57)
    assert post(client, reversal)['financial_effect'] == 'reference_only'
    payload = data(identity, 'REVERSED-MANUAL')
    payload.update(original_posting_id=57, posting_uuid=another['posting_uuid'],
                   original_external_id=another['external_id'], order_no=another['order_no'])
    assert client.post(ROUTE, json=payload).status_code == 409
    no_ledger(engine)


@pytest.mark.parametrize('kind', ['missing_original', 'changed_property', 'stale_mirror', 'stale_assertion', 'bad_actor', 'wrong_route_actor'])
def test_first_assertion_requires_exact_source_and_current_mirror(ctx, kind):
    client, engine, identity, app = ctx
    if kind != 'missing_original':
        post(client, original())
    payload = data(identity)
    if kind in {'changed_property', 'stale_mirror'}:
        with Session(engine) as db:
            mapping = db.query(Beds24BookingMap).one()
            if kind == 'changed_property':
                mapping.beds24_property_id = '909002'
            else:
                mapping.last_synced_at = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
            db.commit()
    elif kind == 'stale_assertion':
        old = datetime.now(timezone.utc) - timedelta(days=2)
        payload['provider_identity']['mirrored_at'] = payload['initial_mirrored_at'] = old.isoformat()
        payload['provider_identity']['retrieved_at'] = (old + timedelta(minutes=1)).isoformat()
        payload['asserted_at'] = (old + timedelta(minutes=2)).isoformat()
    elif kind == 'bad_actor':
        payload['actor_user_id'] = None
    elif kind == 'wrong_route_actor':
        app.dependency_overrides[get_current_user] = lambda: User(username='fictional-unauthorized')
    assert client.post(ROUTE, json=payload).status_code in {403, 409, 422}
    no_ledger(engine)


def test_lost_ack_replay_remains_unverified_when_native_source_later_changes(ctx):
    client, engine, identity, _ = ctx
    post(client, original())
    payload = data(identity)
    receipt = post(client, payload)
    with Session(engine) as db:
        mapping = db.query(Beds24BookingMap).one()
        mapping.beds24_property_id = '909002'
        db.commit()
    assert post(client, payload) == receipt
    assert receipt['provider_posting_state'] == 'unverified'
    no_ledger(engine)



def test_existing_independently_accepted_local_charge_not_posted_twice(ctx):
    client, engine, identity, _ = ctx
    original_receipt = post(client, original())
    with Session(engine) as db:
        accepted = accept_item(db, original_receipt['id'],
            IntegrationReviewDecision(transaction_date=DAY), 'fictional-owner')
        receivable_id = accepted['accepted_receivable_id']
        assert receivable_id
    lead = post(client, data(identity))
    assert lead['status'] == 'ready_for_review' and lead['financial_effect'] == 'reference_only'
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Receivable)) == 1
        assert db.get(Receivable, receivable_id).gross_amount == 100
        assert db.get(IntegrationReviewItem, lead['id']).accepted_receivable_id is None
        assert db.scalar(select(func.count()).select_from(MoneyTransaction)) == 0
        assert db.scalar(select(func.count()).select_from(JournalEntry)) == 0
