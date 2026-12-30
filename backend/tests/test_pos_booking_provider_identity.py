"""Real native mirror -> authorized calendar provider provenance, fictional GET."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.reservations import booking_calendar
from app.core.settings import settings
from app.db.database import Base
from app.models.entities import Beds24BookingMap, Booking
from app.services import beds24_sync_service as sync
from app.services.beds24_service import DEFAULT_BEDS24_SETTINGS


ARRIVAL = '2026-07-16'
DEPARTURE = '2026-07-18'
PROPERTY = '909001'
BOOKING = '4242001'


@pytest.fixture
def db(monkeypatch):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    monkeypatch.setenv('ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID', PROPERTY)
    monkeypatch.setattr(sync, 'load_beds24_settings', lambda _db: {
        **DEFAULT_BEDS24_SETTINGS, 'auto_create_guest': False, 'auto_link_channel': False,
        'auto_create_folio_mirror': False, 'auto_create_receivable_mirror': False,
    })
    with Session(engine) as session:
        yield session
    engine.dispose()


def mirror(db, monkeypatch, **changes):
    payload = {'id': BOOKING, 'propertyId': PROPERTY, 'arrival': ARRIVAL, 'departure': DEPARTURE,
               'status': 'confirmed', 'guestName': 'Fictional Guest', 'roomName': 'FICT-A'}
    payload.update(changes)

    def fetch(_db, *, booking_id, **kwargs):
        assert booking_id == str(payload['id'])
        return [payload], {}, {}

    monkeypatch.setattr(sync, 'fetch_beds24_bookings', fetch)
    return sync.sync_booking_by_id(db, str(payload['id']))


def calendar(db, integration=True):
    user = SimpleNamespace(username=settings.integration_username if integration else 'fictional-frontdesk')
    return booking_calendar(ARRIVAL, DEPARTURE, db=db, user=user)


def test_existing_native_fetch_and_calendar_exact_provider_link(db, monkeypatch):
    result = mirror(db, monkeypatch)
    row = calendar(db)[0]
    identity = row['provider_identity']
    assert row['id'] == result['local_booking_id']
    assert identity['version'] == 1 and identity['state'] == 'mirrored_identity'
    assert identity['source'] == 'accounting_beds24_mirror'
    assert (identity['property_id'], identity['booking_id'], identity['accounting_booking_id']) == (
        PROPERTY, BOOKING, row['id'])
    assert (identity['arrival'], identity['departure']) == (ARRIVAL, DEPARTURE)
    assert datetime.fromisoformat(identity['mirrored_at']) <= datetime.fromisoformat(identity['retrieved_at'])
    assert 'provider_identity' not in calendar(db, integration=False)[0]
    assert row['external_booking_id'] == BOOKING and row['room_name'] == 'FICT-A'


@pytest.mark.parametrize('kind', [
    'missing_property_scope', 'wrong_property', 'malformed_property', 'raw_property_conflict',
    'raw_id_conflict', 'missing_raw_id', 'stale', 'future', 'sync_error',
    'duplicate_map', 'duplicate_local_booking', 'wrong_date', 'cancelled_signal', 'malformed_raw',
])
def test_unavailable_conflicting_source_never_emits_provider_ids(db, monkeypatch, kind):
    result = mirror(db, monkeypatch)
    mapping = db.query(Beds24BookingMap).one()
    booking = db.get(Booking, result['local_booking_id'])
    raw = json.loads(mapping.raw_snapshot)
    if kind == 'missing_property_scope':
        monkeypatch.delenv('ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID')
    elif kind == 'wrong_property':
        mapping.beds24_property_id = '909002'
    elif kind == 'malformed_property':
        mapping.beds24_property_id = 'not-a-provider-property'
    elif kind == 'raw_property_conflict':
        raw['propertyId'] = '909002'
    elif kind == 'raw_id_conflict':
        raw['bookId'] = '4242002'
    elif kind == 'missing_raw_id':
        raw.pop('id')
    elif kind == 'stale':
        mapping.last_synced_at = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    elif kind == 'future':
        mapping.last_synced_at = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    elif kind == 'sync_error':
        mapping.sync_status = 'error'
    elif kind == 'duplicate_map':
        db.add(Beds24BookingMap(beds24_booking_id='4242002', local_booking_id=booking.id,
            beds24_property_id='909002', sync_status='synced'))
    elif kind == 'duplicate_local_booking':
        db.add(Booking(external_source='beds24', external_booking_id=BOOKING,
            guest_name='Another conflicting record', check_in=ARRIVAL, check_out=DEPARTURE))
    elif kind == 'wrong_date':
        raw['departure'] = '2026-07-19'
    elif kind == 'cancelled_signal':
        raw['subStatus'] = 'cancelled'
    if kind == 'malformed_raw':
        mapping.raw_snapshot = '{"id":"4242001","id":"4242001"}'
    else:
        mapping.raw_snapshot = json.dumps(raw)
    db.commit()
    rows = calendar(db)
    assert rows and all(row['provider_identity']['state'] == 'unavailable' for row in rows)
    assert all('property_id' not in row['provider_identity'] and 'booking_id' not in row['provider_identity'] for row in rows)
    assert any(row['external_booking_id'] == BOOKING for row in rows)


def test_local_and_other_external_sources_never_relabelled_as_beds24(db, monkeypatch):
    mirror(db, monkeypatch)
    db.add_all([Booking(guest_name='Fictional local guest', check_in=ARRIVAL, check_out=DEPARTURE),
        Booking(guest_name='Fictional other provider', external_source='other', external_booking_id='4242999',
            check_in=ARRIVAL, check_out=DEPARTURE)])
    db.commit()
    rows = calendar(db)
    assert len(rows) == 3
    assert sum(row['provider_identity']['state'] == 'mirrored_identity' for row in rows) == 1
    assert all(row['provider_identity'].get('reason') == 'local_or_other_source'
               for row in rows if row['external_source'] != 'beds24')
