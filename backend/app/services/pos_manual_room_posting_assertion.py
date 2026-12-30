"""Private receipt of a POS user-entered Beds24 reference; never a posting."""
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import func, or_, select

from app.models.entities import Booking, IntegrationReviewItem, Receivable, ReceivableAdjustment
from app.schemas.integration_review import IntegrationReviewCreate
from app.services.pos_booking_provider_identity import add_pos_provider_identities

EVENT = 'room_charge.manual_posting_assertion'
KIND = 'room_charge_manual_posting_assertion'


def _need(value, status=422):
    if not value:
        raise HTTPException(status, 'Manual posting assertion evidence unavailable.')


def _id(value):
    return type(value) is int and 0 < value <= 2147483647


def _native(value):
    return isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,19}', value)


def _text(value, cap):
    return isinstance(value, str) and 0 < len(value) <= cap and value == value.strip() and value.isprintable()


def _time(value):
    _need(isinstance(value, str) and len(value) <= 48)
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    _need(stamp.tzinfo is not None)
    return stamp


def _day(value):
    _need(isinstance(value, str) and date.fromisoformat(value).isoformat() == value)
    return value


def _cents(value):
    amount = Decimal(str(value)) * 100
    _need(amount.is_finite() and 0 < amount <= 999_999_999 and amount == amount.to_integral_value())
    return int(amount)


def _json(value):
    def unique(pairs):
        out = {}
        for k, v in pairs:
            _need(k not in out, 409)
            out[k] = v
        return out
    _need(isinstance(value, str) and len(value) <= 40_000, 409)
    out = json.loads(value, object_pairs_hook=unique)
    _need(isinstance(out, dict), 409)
    return out


def _shape(payload, now):
    _need(set(payload) == {
        'version', 'event_type', 'assertion_state', 'external_id', 'original_external_id',
        'original_posting_id', 'posting_uuid', 'order_no', 'service_date', 'gross_centavos',
        'booking_snapshot_id', 'provider_identity', 'initial_mirrored_at',
        'user_entered_reference', 'actor_user_id', 'actor_username', 'asserted_at',
    })
    _need(type(payload['version']) is int and payload['version'] == 1 and payload['event_type'] == EVENT
          and payload['assertion_state'] == 'unverified_manual_reference')
    _need(all(_id(payload[k]) for k in ('original_posting_id', 'booking_snapshot_id', 'actor_user_id'))
          and _text(payload['actor_username'], 100) and _text(payload['order_no'], 120))
    uuid = payload['posting_uuid']
    _need(isinstance(uuid, str) and re.fullmatch(r'[A-Za-z0-9._-]{1,80}', uuid)
          and payload['original_external_id'] == 'room-charge:' + uuid)
    _need(type(payload['gross_centavos']) is int and 0 < payload['gross_centavos'] <= 999_999_999)
    reference = payload['user_entered_reference']
    _need(isinstance(reference, str) and reference == reference.strip()
          and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,119}', reference))
    normalized = re.sub(r'[^A-Za-z0-9]', '', reference).upper()
    digest = hashlib.sha256(normalized.encode()).hexdigest()
    _need(payload['external_id'] == 'manual-room-charge:' + digest)
    identity = payload['provider_identity']
    _need(isinstance(identity, dict) and set(identity) == {
        'version', 'state', 'source', 'property_id', 'booking_id', 'accounting_booking_id',
        'arrival', 'departure', 'mirrored_at', 'retrieved_at',
    } and type(identity['version']) is int and identity['version'] == 1
          and identity['state'] == 'mirrored_identity' and identity['source'] == 'accounting_beds24_mirror'
          and _native(identity['property_id']) and _native(identity['booking_id']) and _id(identity['accounting_booking_id']))
    arrival, departure, service = _day(identity['arrival']), _day(identity['departure']), _day(payload['service_date'])
    _need(arrival < departure and arrival <= service <= departure)
    mirrored, retrieved, asserted = (_time(identity['mirrored_at']), _time(identity['retrieved_at']),
                                    _time(payload['asserted_at']))
    _need(_time(payload['initial_mirrored_at']) <= mirrored <= retrieved
          and timedelta(0) <= retrieved - mirrored < timedelta(hours=24)
          and timedelta(seconds=-30) <= asserted - retrieved < timedelta(hours=24)
          and timedelta(seconds=-30) <= asserted - mirrored < timedelta(hours=24)
          and asserted <= now + timedelta(seconds=30))
    return asserted


def _original(db, payload):
    original_id = payload['original_posting_id']
    rows = db.scalars(select(IntegrationReviewItem).where(
        IntegrationReviewItem.source_app == 'pos', IntegrationReviewItem.source_entity_type == 'room_charge',
        IntegrationReviewItem.source_event_id == 'pos:room_charge:' + payload['original_external_id'],
    ).with_for_update().limit(2)).all()
    _need(len(rows) == 1, 409)
    row = rows[0]
    raw = _json(row.payload_json)
    _need(row.status in {'ready_for_review', 'accepted'} and row.financial_effect == 'receivable'
          and row.currency == 'PHP' and row.source_entity_id == str(original_id)
          and raw.get('source_type') == 'pos_room_charge' and raw.get('source_id') == original_id
          and raw.get('external_source') == 'dedicated_pos_cloud'
          and raw.get('external_id') == payload['original_external_id']
          and raw.get('posting_uuid') == payload['posting_uuid']
          and raw.get('order_no') == row.correlation_id == payload['order_no']
          and raw.get('transaction_date') == payload['service_date']
          and not raw.get('reverses_source_type') and raw.get('reverses_source_id') is None
          and _cents(raw.get('gross_amount')) == _cents(row.amount) == payload['gross_centavos'], 409)
    _need(not db.scalars(select(IntegrationReviewItem.id).where(
        IntegrationReviewItem.source_app == 'pos', IntegrationReviewItem.source_entity_type == KIND,
        IntegrationReviewItem.source_entity_id == str(original_id),
    ).limit(1)).first(), 409)
    compact = func.replace(IntegrationReviewItem.payload_json, ' ', '')
    related = db.scalars(select(IntegrationReviewItem).where(
        IntegrationReviewItem.source_app == 'pos', IntegrationReviewItem.source_entity_type == 'room_charge',
        IntegrationReviewItem.id != row.id,
        or_(IntegrationReviewItem.source_entity_id == str(original_id),
            IntegrationReviewItem.correlation_id == row.correlation_id,
            compact.contains(f'"reverses_source_id":{original_id}', autoescape=True)),
    ).limit(101)).all()
    _need(len(related) <= 100, 409)
    for candidate in related:
        evidence = _json(candidate.payload_json)
        _need(candidate.source_entity_id != str(original_id)
              and evidence.get('external_id') != payload['original_external_id']
              and str(evidence.get('reverses_source_id')) != str(original_id), 409)
    if row.status == 'accepted':
        rec = db.get(Receivable, row.accepted_receivable_id)
        _need(rec and rec.source_type == 'pos_room_charge' and rec.source_id == original_id
              and rec.external_source == 'dedicated_pos_cloud' and rec.external_id == payload['original_external_id']
              and rec.transaction_date == payload['service_date']
              and _cents(rec.gross_amount) == payload['gross_centavos']
              and not db.scalars(select(ReceivableAdjustment.id).where(
                  ReceivableAdjustment.receivable_id == rec.id).limit(1)).first(), 409)


def _current_mirror(db, payload, now):
    bound = payload['provider_identity']
    local = db.get(Booking, bound['accounting_booking_id'])
    _need(local is not None, 409)
    current = add_pos_provider_identities(db, [{
        'id': local.id, 'external_source': local.external_source,
        'external_booking_id': local.external_booking_id, 'check_in': local.check_in,
        'check_out': local.check_out, 'status': local.status,
    }], now=now)[0]['provider_identity']
    _need(current.get('state') == 'mirrored_identity'
          and all(current.get(k) == bound[k] for k in (
              'property_id', 'booking_id', 'accounting_booking_id', 'arrival', 'departure',
          )) and _time(current['mirrored_at']) >= _time(bound['mirrored_at']), 409)


def ingest(db, payload):
    """Use the existing review intake and exact reference identity, no posting."""
    from app.services.integration_review_service import create_review_item

    try:
        now = datetime.now(timezone.utc)
        asserted = _shape(payload, now)
        key = 'pos:' + KIND + ':' + payload['external_id']
        review = IntegrationReviewCreate(
            source_app='pos', source_event_id=key, source_entity_type=KIND,
            source_entity_id=str(payload['original_posting_id']), source_revision=1,
            financial_effect='reference_only', amount=0, currency='PHP',
            proposed_links={'target_type': KIND, 'target_id': payload['posting_uuid'],
                            'original_external_id': payload['original_external_id'],
                            'provider_posting_state': 'unverified', 'requires_provider_verification': True},
            payload=payload, correlation_id=payload['order_no'], idempotency_key=key,
        )
        exists = db.scalars(select(IntegrationReviewItem.id).where(
            IntegrationReviewItem.idempotency_key == key)).first()
        if not exists:
            _need(now - asserted < timedelta(hours=24), 409)
            _original(db, payload)
            _current_mirror(db, payload, now)
        # An exact lost-ack replay remains documentary evidence even if the
        # provider mirror later changes. Reused identity with altered evidence
        # is rejected by the strict canonical POS receipt replay guard.
        result = create_review_item(db, review, trusted_manual_posting_assertion=True)
        return {**{k: result[k] for k in ('id', 'status', 'source_event_id', 'idempotency_key', 'financial_effect')},
                'provider_posting_state': 'unverified'}
    except HTTPException:
        db.rollback()
        raise
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError):
        db.rollback()
        raise HTTPException(409, 'Manual posting assertion held for conflicting source evidence.') from None
