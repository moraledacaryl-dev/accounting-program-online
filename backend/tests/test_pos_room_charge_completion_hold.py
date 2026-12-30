"""Real Accounting review acceptance plus existing fictional Beds24 mirror.

No provider calls or real data. A same-name/amount native invoice cannot be
promoted to POS completion without a source-specific binding.
"""
import copy
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

from app.api.integrations_pos_review import room_charge
from app.db.database import Base
from app.models.entities import (
    AuditEvent, Beds24BookingMap, Booking, BookingFolioLine, IntegrationReviewItem,
    JournalEntry, MoneyTransaction, Receivable, ReceivableAdjustment,
)
from app.schemas.cashflow import ReceivableCreate
from app.schemas.integration_review import IntegrationReviewDecision
from app.services import pos_room_charge_completion_hold as proof
from app.services.beds24_sync_service import _upsert_folio_mirror
from app.services.cashflow_service import create_receivable
from app.services.integration_review_service import accept_item

DAY = '2026-07-16'
EXTERNAL = 'room-charge:00000000-0000-4000-8000-000000000055'


def wire(reversed=False):
    return {
        'source_type': 'pos_room_charge_reversal' if reversed else 'pos_room_charge',
        'source_id': 56 if reversed else 55,
        'counterparty_name': 'Fictional Guest',
        'receivable_type': 'guest_balance',
        'transaction_date': DAY,
        'gross_amount': -780 if reversed else 780,
        'external_source': 'dedicated_pos_cloud',
        'external_id': 'room-charge:00000000-0000-4000-8000-000000000056' if reversed else EXTERNAL,
        'posting_uuid': '00000000-0000-4000-8000-000000000056' if reversed else '00000000-0000-4000-8000-000000000055',
        'order_no': 'FICT-ROOM-100', 'room_number': 'FICT-A', 'service_type': 'restaurant',
        'reverses_source_type': 'pos_room_charge' if reversed else None,
        'reverses_source_id': 55 if reversed else None,
    }


@pytest.fixture
def engine():
    result = create_engine('sqlite://')
    Base.metadata.create_all(result)
    yield result
    result.dispose()


def receive(engine, data=None, *, accept=True):
    with Session(engine) as db:
        review = room_charge(data or wire(), db, None)
        if accept:
            review = accept_item(db, review['id'], IntegrationReviewDecision(
                transaction_date=DAY, notes='Fictional independent review',
            ), username='fictional-owner')
        return review


def read(engine, item_id, *, posting_id=55, external_id=EXTERNAL, previous=None):
    calls = []

    def track(_connection, _cursor, statement, *args):
        calls.append(statement)

    event.listen(engine, 'before_cursor_execute', track)
    try:
        with Session(engine) as db:
            result = proof.read_charge_hold(db, review_id=item_id,
                expected_posting_id=posting_id, expected_external_id=external_id,
                expected_local_receipt_sha256=previous)
    finally:
        event.remove(engine, 'before_cursor_execute', track)
    assert all(sql.lstrip().upper().startswith('SELECT') for sql in calls)
    assert result['state'] == 'held' and result['complete'] is False
    assert result['provider_posting'] == result['provider_booking'] == 'unverified'
    assert result['folio_parity'] == result['journal_parity'] == 'unverified'
    return result


def seed_mirror(engine, *, observed=None, linked_id=None):
    # Actual invoice item mirror path creates native line identity. Matching
    # amount, guest, room, posting UUID label or even a manually linked
    # local receivable never creates the missing provider acknowledgment.
    payload = {
        'id': '42', 'propertyId': '999001', 'roomId': '90001', 'roomName': 'FICT-A',
        'status': 'confirmed', 'firstNight': DAY, 'lastNight': DAY,
        'invoiceItems': [
            {'id': '00000000-0000-4000-8000-000000000055',
             'type': 'charge', 'description': 'Cafe room service FICT-ROOM-100',
             'amount': 780, 'lineTotal': 780},
        ],
    }
    with Session(engine) as db:
        booking = Booking(guest_name='Fictional Guest', room_name='FICT-A',
            external_source='beds24', external_booking_id='42', status='confirmed',
            check_in=DAY, check_out='2026-07-17')
        db.add(booking)
        db.flush()
        _upsert_folio_mirror(db, booking, payload, triggered_by='beds24_sync')
        db.flush()
        row = db.scalars(select(BookingFolioLine)).one()
        assert row.external_source == 'beds24' and row.amount == 780
        assert row.external_line_key == 'beds24:42:invoice:invoiceItems:00000000-0000-4000-8000-000000000055'
        if linked_id:
            row.linked_receivable_id = linked_id
        db.add(Beds24BookingMap(beds24_booking_id='42', local_booking_id=booking.id,
            beds24_property_id='999001', beds24_room_id='90001', beds24_status='confirmed',
            sync_status='synced', last_synced_at=(observed or datetime.now(timezone.utc)).isoformat(),
            raw_snapshot=json.dumps(payload)))
        db.commit()


def test_actual_review_acceptance_only_proves_unadjusted_local_receivable(engine):
    assert read(engine, 1234)['reason'] == 'receipt_missing'
    pending = receive(engine, accept=False)
    assert read(engine, pending['id'])['reason'] == 'receipt_not_accepted'
    accepted = receive(engine)
    assert accepted['id'] == pending['id'] and accepted['status'] == 'accepted'
    assert accepted['accepted_receivable_id'] and not accepted['accepted_journal_entry_id']
    result = read(engine, accepted['id'])
    assert result['reason'] == 'provider_binding_unavailable'
    assert result['local_receivable'] == 'accepted_unadjusted' and result['local_gross_centavos'] == 78000
    assert 'Fictional Guest' not in json.dumps(result) and 'FICT-' not in json.dumps(result)
    assert read(engine, accepted['id'], previous=result['local_receipt_sha256'])['local_receipt_sha256'] == result['local_receipt_sha256']
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Receivable)) == 1
        assert db.scalar(select(func.count()).select_from(MoneyTransaction)) == 0
        assert db.scalar(select(func.count()).select_from(JournalEntry)) == 0


@pytest.mark.parametrize('stale', [False, True])
def test_native_invoice_matching_all_unbound_hints_does_not_complete(engine, stale):
    accepted = receive(engine)
    seed_mirror(engine, observed=datetime.now(timezone.utc) - timedelta(days=3) if stale else None)
    result = read(engine, accepted['id'])
    assert result['reason'] == 'provider_binding_unavailable'
    assert result['local_receivable'] == 'accepted_unadjusted'


def test_manually_linked_folio_without_provider_acknowledgment_is_held(engine):
    accepted = receive(engine)
    seed_mirror(engine, linked_id=accepted['accepted_receivable_id'])
    assert read(engine, accepted['id'])['reason'] == 'unbound_folio_link'


@pytest.mark.parametrize('status', ['pending', 'accepted'])
def test_real_reversal_review_holds_original_and_does_not_create_receivable(engine, status):
    accepted = receive(engine)
    reversal = receive(engine, wire(True), accept=status == 'accepted')
    assert reversal['financial_effect'] == 'reference_only'
    assert read(engine, accepted['id'])['reason'] == 'reversal_or_duplicate_review'
    assert read(engine, reversal['id'], posting_id=56, external_id=wire(True)['external_id'])['reason'] == 'reversal_or_duplicate_review'
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Receivable)) == 1
        assert db.scalar(select(func.count()).select_from(ReceivableAdjustment)) == 0


def test_actual_legacy_reversal_adjustment_holds_local_gross(engine):
    accepted = receive(engine)
    reversal = wire(True)
    with Session(engine) as db:
        create_receivable(db, ReceivableCreate(
            source_type=reversal['source_type'], source_id=56, counterparty_name='Fictional Guest',
            receivable_type='guest_balance', transaction_date=DAY, gross_amount=-780,
            external_source='dedicated_pos_cloud', external_id=reversal['external_id'],
            reverses_source_type='pos_room_charge', reverses_source_id=55,
        ))
    assert read(engine, accepted['id'])['reason'] == 'receivable_changed'


def test_duplicate_original_identity_is_held_even_if_second_review_unaccepted(engine):
    accepted = receive(engine)
    second = wire()
    second.update(posting_uuid='fictional-other-uuid', external_id='room-charge:fictional-other-uuid')
    receive(engine, second, accept=False)
    assert read(engine, accepted['id'])['reason'] == 'reversal_or_duplicate_review'


@pytest.mark.parametrize('tamper', [
    'wrong_receivable_amount', 'wrong_source_type', 'wrong_date', 'missing_audit',
    'changed_audit', 'wrong_review_amount', 'wrong_payload_identity', 'malformed_payload',
    'changed_links', 'wrong_acceptance_journal', 'collection_link',
])
def test_mismatched_or_incomplete_local_evidence_is_held(engine, tamper):
    accepted = receive(engine)
    assert read(engine, accepted['id'])['local_receivable'] == 'accepted_unadjusted'
    with Session(engine) as db:
        row = db.get(IntegrationReviewItem, accepted['id'])
        rec = db.get(Receivable, row.accepted_receivable_id)
        audit = db.scalars(select(AuditEvent).where(AuditEvent.action == 'accepted',
            AuditEvent.entity_type == 'integration_review_item', AuditEvent.entity_id == row.id)).one()
        if tamper == 'wrong_receivable_amount':
            rec.gross_amount = 781
        elif tamper == 'wrong_source_type':
            rec.source_type = 'booking'
        elif tamper == 'wrong_date':
            rec.posted_at = '2026-07-17'
        elif tamper == 'missing_audit':
            db.delete(audit)
        elif tamper == 'changed_audit':
            audit.username = 'fictional-other'
        elif tamper == 'wrong_review_amount':
            row.amount = 781
        elif tamper == 'wrong_payload_identity':
            wrong = wire()
            wrong['source_id'] = 999
            row.payload_json = json.dumps(wrong)
        elif tamper == 'malformed_payload':
            row.payload_json = '{"source_id":55,"source_id":55}'
        elif tamper == 'changed_links':
            links = json.loads(row.proposed_links_json)
            links['reverses_source_id'] = 55
            row.proposed_links_json = json.dumps(links)
        elif tamper == 'wrong_acceptance_journal':
            row.accepted_journal_entry_id = 999
        elif tamper == 'collection_link':
            # Corrupted fixture representing a later unrelated ledger link.
            # No actual collection is created by the checker.
            rec.amount_collected = 50
            rec.balance_due = 730
        db.commit()
    result = read(engine, accepted['id'])
    assert result['local_receivable'] == 'unverified'
    assert 'local_gross_centavos' not in result


def test_changed_snapshot_and_stale_reader_are_held(engine, monkeypatch):
    accepted = receive(engine)
    pin = read(engine, accepted['id'])['local_receipt_sha256']
    assert read(engine, accepted['id'], previous='a' * 64)['reason'] == 'snapshot_stale_or_changed'
    started = datetime.now(timezone.utc)
    moments = iter([started, started + timedelta(minutes=3)])
    monkeypatch.setattr(proof, '_moment', lambda: next(moments))
    assert read(engine, accepted['id'], previous=pin)['reason'] == 'snapshot_stale_or_changed'


def test_wrong_source_pin_and_existing_session_are_held(engine):
    accepted = receive(engine)
    assert read(engine, accepted['id'], posting_id=99)['reason'] == 'invalid_source_identity'
    assert read(engine, accepted['id'], external_id='room-charge:other')['reason'] == 'invalid_source_identity'
    with Session(engine) as db:
        db.scalars(select(Receivable)).all()
        result = proof.read_charge_hold(db, review_id=accepted['id'], expected_posting_id=55,
            expected_external_id=EXTERNAL)
        assert result['reason'] == 'snapshot_stale_or_changed'


def test_same_order_other_original_does_not_infer_booking_or_duplicate_money(engine):
    accepted = receive(engine)
    unrelated = copy.deepcopy(wire())
    unrelated.update(source_id=57, posting_uuid='fictional-third-uuid', external_id='room-charge:fictional-third-uuid')
    receive(engine, unrelated, accept=False)
    assert read(engine, accepted['id'])['reason'] == 'provider_binding_unavailable'
