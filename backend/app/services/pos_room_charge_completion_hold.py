"""Private, read-only POS room-charge evidence; never provider completion.

Accounting acceptance currently creates a distinct POS receivable. Neither its
receipt nor its accepted target binds the Beds24 property, booking, immutable
provider invoice line or posting acknowledgment. Never match room/guest/amount.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import re
from typing import Literal, NotRequired, TypedDict

from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.models.entities import (
    AuditEvent, BookingFolioLine, IntegrationReviewItem, MoneyTransaction,
    Receivable, ReceivableAdjustment,
)

MAX_RELATED = 100
Reason = Literal[
    'receipt_missing', 'receipt_not_accepted', 'invalid_source_identity',
    'local_evidence_conflict', 'reversal_or_duplicate_review',
    'receivable_changed', 'unbound_folio_link', 'snapshot_stale_or_changed',
    'provider_binding_unavailable',
]


class HeldRoomCharge(TypedDict):
    state: Literal['held']
    complete: Literal[False]
    reason: Reason
    provider_posting: Literal['unverified']
    provider_booking: Literal['unverified']
    folio_parity: Literal['unverified']
    journal_parity: Literal['unverified']
    local_receivable: Literal['unverified', 'accepted_unadjusted']
    observed_at: str
    local_receipt_sha256: NotRequired[str]
    local_gross_centavos: NotRequired[int]


class _Hold(ValueError):
    def __init__(self, reason: Reason):
        self.reason = reason


def _moment():
    return datetime.now(timezone.utc)


def _need(condition, reason: Reason = 'local_evidence_conflict'):
    if not condition:
        raise _Hold(reason)


def _json(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate JSON key.')
            result[key] = value
        return result

    def invalid_constant(_):
        raise ValueError('Invalid JSON number.')

    _need(isinstance(text, str) and len(text) <= 32_000)
    value = json.loads(text, object_pairs_hook=unique, parse_constant=invalid_constant)
    _need(isinstance(value, dict))
    return value


def _hash(value):
    encoded = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
    return sha256(encoded.encode()).hexdigest()


def _stamp(value):
    _need(isinstance(value, str) and len(value) <= 48 and 'T' in value)
    parsed = datetime.fromisoformat(value)
    _need(parsed.tzinfo is not None)
    return parsed


def _day(value):
    _need(isinstance(value, str) and date.fromisoformat(value).isoformat() == value)
    return value


def _cents(value):
    _need(type(value) in (int, float, str, Decimal))
    amount = Decimal(str(value)) * 100
    _need(amount.is_finite() and 0 <= amount <= 999_999_999 and amount == amount.to_integral_value())
    return int(amount)


def _held(reason: Reason, observed, *, digest=None, cents=None) -> HeldRoomCharge:
    result: HeldRoomCharge = {
        'state': 'held', 'complete': False, 'reason': reason,
        'provider_posting': 'unverified', 'provider_booking': 'unverified',
        'folio_parity': 'unverified', 'journal_parity': 'unverified',
        'local_receivable': 'accepted_unadjusted' if digest else 'unverified',
        'observed_at': observed.isoformat(),
    }
    if digest:
        result.update(local_receipt_sha256=digest, local_gross_centavos=cents)
    return result


def _one(db, query):
    rows = db.scalars(query.limit(2)).all()
    _need(len(rows) == 1)
    return rows[0]


def _related(db, review, posting_id, external_id, receivable):
    # The current POS reversal producer retains the original order correlation
    # and numeric reverses_source_id. Inspect that exact lineage, plus
    # candidates with changed correlation or another claimed accepted target.
    # JSON text lookup is deliberately candidate-only, never a positive match.
    compact = func.replace(IntegrationReviewItem.payload_json, ' ', '')
    rows = db.scalars(select(IntegrationReviewItem).where(
        IntegrationReviewItem.source_app == 'pos',
        IntegrationReviewItem.source_entity_type == 'room_charge',
        IntegrationReviewItem.id != review.id,
        or_(
            IntegrationReviewItem.source_entity_id == str(posting_id),
            IntegrationReviewItem.correlation_id == review.correlation_id,
            IntegrationReviewItem.accepted_receivable_id == receivable.id,
            compact.contains(f'"reverses_source_id":{posting_id}', autoescape=True),
            compact.contains(f'"reverses_source_id":"{posting_id}"', autoescape=True),
            compact.contains(json.dumps(external_id), autoescape=True),
        ),
    ).limit(MAX_RELATED + 1)).all()
    _need(len(rows) <= MAX_RELATED, 'reversal_or_duplicate_review')
    for candidate in rows:
        payload = _json(candidate.payload_json)
        _need(
            candidate.source_entity_id != str(posting_id)
            and candidate.accepted_receivable_id != receivable.id
            and str(payload.get('source_id')) != str(posting_id)
            and payload.get('external_id') != external_id
            and str(payload.get('reverses_source_id')) != str(posting_id),
            'reversal_or_duplicate_review',
        )
    _need(not db.scalars(select(Receivable.id).where(
        Receivable.id != receivable.id, Receivable.source_type == 'pos_room_charge',
        Receivable.source_id == posting_id,
    ).limit(1)).first(), 'reversal_or_duplicate_review')


def read_charge_hold(db, *, review_id: int, expected_posting_id: int, expected_external_id: str,
                     expected_local_receipt_sha256: str | None = None) -> HeldRoomCharge:
    """Check one exact original local receipt; provider/folio/journal stay held.

    Operates in a fresh session and rejects a changed previously pinned receipt,
    competing reviews/reversals, adjustments, collections or a local folio link.
    No live provider call, no new journal or settlement, no guessed booking.
    """
    started = _moment()
    try:
        _need(
            type(review_id) is int and 0 < review_id <= 2147483647
            and type(expected_posting_id) is int and 0 < expected_posting_id <= 2147483647
            and isinstance(expected_external_id, str)
            and re.fullmatch(r'room-charge:[A-Za-z0-9._-]{1,120}', expected_external_id)
            and (expected_local_receipt_sha256 is None or
                 isinstance(expected_local_receipt_sha256, str)
                 and re.fullmatch(r'[0-9a-f]{64}', expected_local_receipt_sha256)),
            'invalid_source_identity',
        )
        _need(not db.in_transaction() and not db.new and not db.dirty and not db.deleted,
              'snapshot_stale_or_changed')
        if db.get_bind().dialect.name == 'postgresql':
            conn = db.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
            conn.exec_driver_sql('SET TRANSACTION READ ONLY')
        with db.no_autoflush:
            review = db.get(IntegrationReviewItem, review_id)
            _need(review is not None, 'receipt_missing')
            _need(review.source_app == 'pos' and review.source_entity_type == 'room_charge'
                  and review.source_entity_id == str(expected_posting_id)
                  and review.source_revision == 1 and review.currency == 'PHP'
                  and review.source_event_id == review.idempotency_key == 'pos:room_charge:' + expected_external_id,
                  'invalid_source_identity')
            payload = _json(review.payload_json)
            _need(payload.get('source_id') == expected_posting_id and type(payload.get('source_id')) is int
                  and payload.get('external_source') == 'dedicated_pos_cloud'
                  and payload.get('external_id') == expected_external_id
                  and expected_external_id == 'room-charge:' + str(payload.get('posting_uuid') or expected_posting_id),
                  'invalid_source_identity')
            _need(payload.get('source_type') == 'pos_room_charge'
                  and not payload.get('reverses_source_type') and payload.get('reverses_source_id') is None
                  and review.financial_effect == 'receivable', 'reversal_or_duplicate_review')
            _need(review.status == 'accepted', 'receipt_not_accepted')
            _need(review.accepted_receivable_id and review.reviewed_by and review.reviewed_at
                  and not any((review.accepted_transaction_id, review.accepted_journal_entry_id,
                               review.accepted_payable_id, review.proposed_account_id, review.rejection_reason)))
            reviewed = _stamp(review.reviewed_at)
            _need(reviewed <= started)
            cents = _cents(payload.get('gross_amount'))
            _need(cents > 0 and _cents(review.amount) == cents)
            order_no = payload.get('order_no')
            _need(isinstance(order_no, str) and order_no.strip() == order_no and 0 < len(order_no) <= 120
                  and review.correlation_id == order_no)
            service_date = _day(payload.get('transaction_date'))
            links = _json(review.proposed_links_json)
            expected_links = {
                'counterparty_name': payload.get('counterparty_name'),
                'receivable_type': 'guest_balance',
                'transaction_date': service_date,
                'source_type': 'pos_room_charge',
                'source_id': expected_posting_id,
                'reverses_source_type': None,
                'reverses_source_id': None,
            }
            _need(links == expected_links and payload.get('receivable_type') == 'guest_balance'
                  and isinstance(links['counterparty_name'], str) and links['counterparty_name'].strip()
                  and _json(review.validation_json).get('valid') is True
                  and not _json(review.proposed_journal_json))
            receivable = db.get(Receivable, review.accepted_receivable_id)
            _need(receivable and receivable.source_type == 'pos_room_charge'
                  and receivable.source_id == expected_posting_id
                  and receivable.external_source == 'dedicated_pos_cloud'
                  and receivable.external_id == expected_external_id
                  and receivable.receivable_type == 'guest_balance'
                  and receivable.counterparty_name == links['counterparty_name']
                  and receivable.transaction_date == receivable.posted_at == service_date
                  and receivable.bir_include is False)
            audit = _one(db, select(AuditEvent).where(
                AuditEvent.entity_type == 'integration_review_item',
                AuditEvent.entity_id == review.id, AuditEvent.action == 'accepted',
            ))
            data = _json(audit.after_json)
            _need(audit.username == review.reviewed_by and audit.source_app == 'pos'
                  and audit.correlation_id == review.correlation_id
                  and data.get('status') == 'accepted'
                  and data.get('accepted_receivable_id') == receivable.id
                  and all(data.get(key) is None for key in (
                      'accepted_transaction_id', 'accepted_journal_entry_id', 'accepted_payable_id', 'payable_adjustment',
                  )))
            _related(db, review, expected_posting_id, expected_external_id, receivable)
            _need(_cents(receivable.gross_amount) == cents and _cents(receivable.balance_due) == cents
                  and _cents(receivable.amount_collected) == 0 and receivable.status == 'open'
                  and not receivable.closed_at, 'receivable_changed')
            _need(not db.scalars(select(ReceivableAdjustment.id).where(
                ReceivableAdjustment.receivable_id == receivable.id).limit(1)).first()
                  and not db.scalars(select(MoneyTransaction.id).where(
                      MoneyTransaction.receivable_id == receivable.id).limit(1)).first(), 'receivable_changed')
            # A linked local folio line is not itself a provider line receipt.
            # Hold, rather than assume a second receivable or a posting.
            _need(not db.scalars(select(BookingFolioLine.id).where(
                BookingFolioLine.linked_receivable_id == receivable.id).limit(1)).first(), 'unbound_folio_link')
            digest = _hash({
                'receipt': review.id, 'source_event': review.source_event_id,
                'payload': payload, 'links': links, 'validation': _json(review.validation_json),
                'reviewed_at': review.reviewed_at, 'reviewed_by': review.reviewed_by,
                'accepted_receivable_id': receivable.id, 'posted_date': receivable.posted_at,
                'centavos': cents, 'acceptance_audit_id': audit.id, 'acceptance_audit': data,
            })
        observed = _moment()
        _need(timedelta(0) <= observed - started <= timedelta(minutes=2)
              and (expected_local_receipt_sha256 is None or expected_local_receipt_sha256 == digest),
              'snapshot_stale_or_changed')
        # Never infer completion from a same-room/same-price Beds24 invoice
        # or a mirrored balance: no producer-authenticated binding exists.
        return _held('provider_binding_unavailable', observed, digest=digest, cents=cents)
    except _Hold as exc:
        return _held(exc.reason, started)
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError, SQLAlchemyError):
        return _held('local_evidence_conflict', started)
