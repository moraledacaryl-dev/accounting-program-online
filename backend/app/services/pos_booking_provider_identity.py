"""Bounded provider identity from existing successful Accounting Beds24 mirror.

Not an in-house/occupancy claim, live provider acknowledgment, or a write.
"""
import json
import os
import re
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from app.models.entities import Beds24BookingMap, Booking


ACTIVE = {'confirmed', 'checked_in'}
POSITIVE = {'new', 'reserved', 'confirmed', 'booked', 'arrived', 'checkedin',
            'checked_in', 'inhouse', 'in_house', 'staying'}
NEGATIVE = {'cancelled', 'canceled', 'noshow', 'no_show', 'checkedout', 'checked_out',
            'departed', 'completed', 'blocked', 'blackout', 'out_of_service',
            'outofservice', 'black', 'waitlist', 'nonpayment', 'allotment'}
MAX_CALENDAR_ROWS = 2500


def _id(value):
    if type(value) is int:
        value = str(value)
    return value if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,19}', value) else None


def _stamp(value):
    if not isinstance(value, str) or not re.fullmatch(
        r'[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)?', value
    ):
        raise ValueError('Malformed mirror timestamp.')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _raw(value):
    def unique(pairs):
        d = {}
        for key, val in pairs:
            if key in d:
                raise ValueError('Duplicate raw key.')
            d[key] = val
        return d

    if not isinstance(value, str) or len(value) > 1_000_000:
        raise ValueError('Unavailable raw mirror.')
    d = json.loads(value, object_pairs_hook=unique)
    if not isinstance(d, dict):
        raise ValueError('Malformed raw mirror.')
    return d


def _absent(reason):
    return {'version': 1, 'state': 'unavailable', 'reason': reason}


def _date(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError('Invalid source date.')
    return value


def _project(row, mapping, property_id, counts, now):
    if row.get('external_source') != 'beds24':
        return _absent('local_or_other_source')
    booking_id = _id(row.get('external_booking_id'))
    if not property_id or not booking_id or len(mapping) != 1 or counts.get(booking_id) != 1:
        return _absent('mapping_missing_or_conflicting')
    m = mapping[0]
    try:
        if (m.local_booking_id != row['id'] or m.beds24_booking_id != booking_id or
                m.beds24_property_id != property_id or m.sync_status != 'synced' or m.last_error or
                row.get('status') not in ACTIVE):
            return _absent('mapping_missing_or_conflicting')
        mirrored = _stamp(m.last_synced_at)
        if not timedelta(0) <= now - mirrored < timedelta(hours=24):
            return _absent('mirror_stale')
        raw = _raw(m.raw_snapshot)
        ids = [_id(raw[k]) for k in ('id', 'bookingId', 'booking_id', 'bookId', 'book_id')
               if k in raw and raw[k] not in (None, '')]
        if not ids or any(x != booking_id for x in ids) or _id(raw.get('propertyId')) != property_id:
            return _absent('raw_identity_conflict')
        arrival, departure = _date(row['check_in']), _date(row['check_out'])
        raw_arrival = [raw[k] for k in ('arrival', 'checkIn') if k in raw and raw[k] not in (None, '')]
        raw_departure = [raw[k] for k in ('departure', 'checkOut') if k in raw and raw[k] not in (None, '')]
        if (arrival >= departure or arrival != m.beds24_check_in or departure != m.beds24_check_out
                or not raw_arrival or not raw_departure or any(x != arrival for x in raw_arrival)
                or any(x != departure for x in raw_departure)):
            return _absent('raw_identity_conflict')
        statuses = {str(raw.get(k) or '').strip().lower() for k in ('status', 'subStatus', 'statusCode')} - {''}
        if statuses & NEGATIVE or not statuses & POSITIVE or str(m.beds24_status or '').strip().lower() not in statuses:
            return _absent('raw_identity_conflict')
        return {
            'version': 1, 'state': 'mirrored_identity', 'source': 'accounting_beds24_mirror',
            'property_id': property_id, 'booking_id': booking_id, 'accounting_booking_id': row['id'],
            'arrival': arrival, 'departure': departure, 'mirrored_at': mirrored.isoformat(),
            'retrieved_at': now.isoformat(),
        }
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return _absent('raw_identity_conflict')


def add_pos_provider_identities(db, rows, *, now=None):
    """Extend only an authorized existing calendar response with native identity.

    The same existing property scope used for Reception is required. No property
    inference from a name or client-supplied ID. Other calendar users do not call
    this projection, and a missing or stale source yields a typed unavailable
    value without property or booking identifiers.
    """
    now = now or datetime.now(timezone.utc)
    prop = _id(os.getenv('ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID', '').strip())
    ids = {row['id'] for row in rows if row.get('external_source') == 'beds24'}
    external = {v for row in rows if row.get('external_source') == 'beds24'
                if (v := _id(row.get('external_booking_id')))}
    if not prop or not ids or len(rows) > MAX_CALENDAR_ROWS:
        return [{**row, 'provider_identity': _absent('local_or_other_source' if row.get('external_source') != 'beds24'
                                                   else 'mapping_missing_or_conflicting')} for row in rows]
    # Bounded batches, including conflicting associations rather than filtering
    # away a second (wrong-property) map before the uniqueness check.
    by_local = {}
    counts = {}
    for values in [list(ids)[i:i + 250] for i in range(0, len(ids), 250)]:
        mappings = db.scalars(select(Beds24BookingMap).where(
            Beds24BookingMap.local_booking_id.in_(values)).limit(501)).all()
        if len(mappings) > 500:
            return [{**row, 'provider_identity': _absent('mapping_missing_or_conflicting')} for row in rows]
        for m in mappings:
            by_local.setdefault(m.local_booking_id, []).append(m)
    for values in [list(external)[i:i + 250] for i in range(0, len(external), 250)]:
        matches = db.execute(select(Booking.external_booking_id).where(
            Booking.external_source == 'beds24', Booking.external_booking_id.in_(values)).limit(501)).scalars().all()
        if len(matches) > 500:
            return [{**row, 'provider_identity': _absent('mapping_missing_or_conflicting')} for row in rows]
        for key in matches:
            counts[key] = counts.get(key, 0) + 1
    return [{**row, 'provider_identity': _project(row, by_local.get(row['id'], []), prop, counts, now)}
            for row in rows]
