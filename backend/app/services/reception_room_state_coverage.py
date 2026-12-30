"""Read-only Reception room-state coverage guard over the existing native mirror.

A product catalog is not a nightly availability calendar. A scheduled booking
or Accounting checked-in status is not proof of physical occupancy. Only a
positive, exact native Beds24 black-status physical room subset is supported;
even that is not a complete block census. No provider calls or cache writes.
"""
import json
import re
from datetime import timedelta, datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.exc import SQLAlchemyError

from app.services import parent_booked_room_proof as booked
from app.services import reception_room_catalog as catalog
from app.services.reception_beds24_schedule import (
    AMBIGUOUS_ACTIVE_SUB_STATUSES, CANCELLED_SUB_STATUSES, STATUSES, SUB_STATUSES,
    ScheduleUnavailable, _date,
)

ZONE = ZoneInfo('Asia/Manila')
BLOCK_TTL = timedelta(minutes=10)
COVERAGE = 'partial_room_state_guard'
BLACK_SUBSET = 'positive_mirrored_provider_black_rooms'


def _require(value):
    if not value:
        raise ValueError('Room-state evidence held')


def _pairs(values):
    obj = dict(values)
    _require(len(obj) == len(values))
    return obj


def _unknown():
    return {'coverage': 'unknown', 'count': None, 'observed_at': None}


def _unavailable(reason):
    return {'state': 'unavailable', 'count': None, 'reason': reason}


def _raw(mapping):
    result = json.loads(mapping.raw_snapshot or '{}', object_pairs_hook=_pairs)
    _require(isinstance(result, dict))
    return result


def _identity(mapping, booking, raw, prop, day, verified, config, now):
    # These are native raw source facts, never local free-text room labels.
    source = catalog._id(raw.get('id'))
    rid, uid = catalog._id(raw.get('roomId')), catalog._id(raw.get('unitId'))
    arrival, departure = _date(raw.get('arrival')), _date(raw.get('departure'))
    _require(source and source == mapping.beds24_booking_id == booking.external_booking_id
             and booking.external_source == 'beds24' and mapping.local_booking_id == booking.id
             and mapping.sync_status == 'synced'
             and catalog._id(raw.get('propertyId')) == prop == mapping.beds24_property_id
             and rid and uid and rid == mapping.beds24_room_id and uid == mapping.beds24_unit_id
             and arrival.isoformat() == mapping.beds24_check_in == booking.check_in
             and departure.isoformat() == mapping.beds24_check_out == booking.check_out
             and arrival <= day < departure and raw.get('status') == mapping.beds24_status
             and type(raw.get('roomQty')) is int and raw['roomQty'] == 1)
    stamp = booked._stamp(mapping.last_synced_at)
    # The canonical native importer writes naive UTC; only that documented
    # legacy shape may be interpreted as UTC.
    if stamp is None:
        raw_stamp = mapping.last_synced_at
        _require(isinstance(raw_stamp, str) and re.fullmatch(
            r'[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?', raw_stamp))
        stamp = datetime.fromisoformat(raw_stamp).replace(tzinfo=timezone.utc)
    _require(stamp.utcoffset() == timedelta(0) and stamp.astimezone(ZONE).date() == day and timedelta(0) <= now - stamp < BLOCK_TTL)
    entry = verified.get(rid)
    _require(entry and uid == entry['unit_id'] and entry['local_room_id'] == booking.room_id
             and config.get('room_map_by_room_id', {}).get(rid) == booking.room_id
             and config.get('room_map_by_unit_id', {}).get(uid, booking.room_id) == booking.room_id)
    return rid, uid, entry, stamp


def _black_subset(records, day, now, prop, verified, evidence, config):
    """Report only explicitly mapped native black-status physical products.

    A virtual product's sale closure does not prove its physical components
    are blocked. Hold on a virtual black record or a block/active collision.
    """
    if len(records) > 100:
        return _unknown()
    try:
        candidates = []
        for mapping, booking in records:
            raw = _raw(mapping)
            if any(str(value or '').strip().casefold() == 'black' for value in (
                    mapping.beds24_status, raw.get('status'), raw.get('statusCode'))):
                candidates.append((mapping, booking, raw))
        if not candidates:
            return _unknown()  # zero would claim a full block manifest
        black_ids, seen, oldest = set(), set(), None
        for mapping, booking, raw in candidates:
            # Checkout boundary is not a scheduled overnight blackout, but
            # any malformed/conflicting black source still holds the subset.
            arrival, departure = _date(raw.get('arrival')), _date(raw.get('departure'))
            _require(arrival < departure and arrival.isoformat() == mapping.beds24_check_in
                     and departure.isoformat() == mapping.beds24_check_out)
            if departure == day:
                continue
            _require(raw.get('status') == 'black' and raw.get('subStatus') == 'none'
                     and raw.get('statusCode') in (None, '', 'black')
                     and booking.status == 'confirmed')
            rid, uid, entry, stamp = _identity(mapping, booking, raw, prop, day, verified, config, now)
            _require(entry['kind'] == 'physical' and mapping.beds24_booking_id not in seen)
            seen.add(mapping.beds24_booking_id)
            black_ids.add(entry['local_room_id'])
            oldest = stamp if oldest is None else min(oldest, stamp)
        if not black_ids:
            return _unknown()

        # Check any potentially concurrent scheduled booking for an explicit
        # intersection with the physical black-status set. Never translate
        # an active local status or an arrival/departure into occupied/free.
        active = {}
        for mapping, booking in records:
            if mapping.beds24_booking_id in seen:
                continue
            raw = _raw(mapping)
            status, sub = raw.get('status'), raw.get('subStatus')
            _require(status in STATUSES and sub in SUB_STATUSES
                     and status == mapping.beds24_status)
            arrival, departure = _date(raw.get('arrival')), _date(raw.get('departure'))
            _require(arrival < departure and arrival.isoformat() == mapping.beds24_check_in
                     and departure.isoformat() == mapping.beds24_check_out)
            if not arrival <= day < departure or status not in ('confirmed', 'new') or sub in CANCELLED_SUB_STATUSES:
                continue
            _require(sub not in AMBIGUOUS_ACTIVE_SUB_STATUSES
                     and raw.get('statusCode') in (None, '', status)
                     and booking.status in ('confirmed', 'checked_in', 'checked_out'))
            rid, uid, _, _ = _identity(mapping, booking, raw, prop, day, verified, config, now)
            _require(mapping.beds24_booking_id not in active)
            active[mapping.beds24_booking_id] = (arrival.isoformat(), departure.isoformat(), status, sub, True, rid, uid, 1)
        # Reuse exact existing combined-room mapping for scheduled bookings.
        # Applying it to black virtual products would be unsupported, hence
        # the physical-only check above.
        active_ids = set(booked._physical_ids(active, verified, evidence, config))
        _require(not black_ids & active_ids)
        return {'coverage': BLACK_SUBSET, 'count': len(black_ids), 'observed_at': oldest.isoformat()}
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError, ScheduleUnavailable):
        return _unknown()


def room_state_coverage(db, *, property_id, now, records, config):
    """Only call inside the existing authorized Reception mirror read.

    All unsupported counts are always null, even if the known booked subset
    covers every room, the mirror is empty, or there are black-status rows.
    """
    day = now.astimezone(ZONE).date()
    result = {
        'coverage': COVERAGE, 'property_id': property_id, 'business_date': day.isoformat(),
        'observed_at': now.isoformat(), 'physical_registry': _unknown(),
        'black_status_subset': _unknown(), 'complete_block_manifest': False,
        'availability': _unavailable('provider_availability_and_complete_blocks_missing'),
        'physical_occupancy': _unavailable('authoritative_physical_occupancy_missing'),
    }
    if not catalog.enabled() or config.get('enabled') is not True or not catalog._id(property_id):
        return result
    try:
        verified, evidence = booked._catalog_context(db, property_id, config, now)
        physical = {entry['local_room_id'] for entry in verified.values() if entry['kind'] == 'physical'}
        _require(physical and len(physical) <= catalog.MAX_PRODUCTS)
        verified_at = booked._stamp(evidence['verified_at'])
        _require(verified_at and timedelta(0) <= now - verified_at < catalog.TTL)
        result['physical_registry'] = {'coverage': 'complete_verified_room_registry',
            'count': len(physical), 'observed_at': verified_at.isoformat()}
        result['black_status_subset'] = _black_subset(records, day, now, property_id, verified, evidence, config)
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError, SQLAlchemyError):
        pass
    return result
