"""Fictional POS #174 settlement and refund envelopes at the Review Inbox boundary."""
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.integrations_pos_review import cashflow
from app.db.database import Base
from app.models.entities import IntegrationReviewItem, MoneyTransaction


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def message(refund=False):
    return dict(transaction_date='2026-12-28', direction='out' if refund else 'in',
                financial_account_id=1, module='restaurant', category='POS Refund' if refund else 'POS Settlement',
                payment_method='gcash', reference_no='TEST-REF', amount=40 if refund else 100,
                linked_record_type='pos_refund_payment' if refund else 'pos_order_payment',
                linked_record_id=301 if refund else 101, external_source='dedicated_pos_cloud',
                external_id='refund-payment:301' if refund else 'TEST-REF', auto_post_accounting=False)


def test_same_reference_allows_separate_refund_and_exact_retries(db):
    for refund in (False, True):
        body = message(refund)
        first = cashflow(body, db, None)
        assert cashflow(dict(reversed(list(body.items()))), db, None)['id'] == first['id']
    assert [r.financial_effect for r in db.query(IntegrationReviewItem).order_by(IntegrationReviewItem.id)] == ['cash_in', 'cash_out']
    assert db.query(MoneyTransaction).count() == 0


@pytest.mark.parametrize('refund,change', [
    (False, dict(linked_record_id=102)), (False, dict(financial_account_id=2)),
    (True, dict(amount=50)), (True, dict(payment_method='cash')), (True, dict(direction='in')),
])
def test_changed_evidence_cannot_acknowledge_the_original(db, refund, change):
    body = message(refund)
    first = cashflow(body, db, None)
    with pytest.raises(HTTPException) as conflict:
        cashflow({**body, **change}, db, None)
    assert conflict.value.status_code == 400
    assert 'TEST-REF' not in conflict.value.detail
    assert db.query(IntegrationReviewItem).count() == 1
    assert cashflow(body, db, None)['payload'] == first['payload']
    assert db.query(MoneyTransaction).count() == 0


@pytest.mark.parametrize('changed', [False, True])
def test_concurrent_insert_winner_must_match(db, monkeypatch, changed):
    from sqlalchemy.orm import Query

    body = message()
    first = cashflow(body, db, None)
    # Simulate the winner becoming visible only at the unique insert, after
    # both the idempotency and source-revision lookups missed it.
    original = Query.first
    misses = 2

    def first_after_insert(query):
        nonlocal misses
        if misses and query.column_descriptions[0]['entity'] is IntegrationReviewItem:
            misses -= 1
            return None
        return original(query)

    monkeypatch.setattr(Query, 'first', first_after_insert)
    if changed:
        with pytest.raises(HTTPException) as conflict:
            cashflow({**body, 'amount': 101}, db, None)
        assert conflict.value.status_code == 400
    else:
        assert cashflow(body, db, None)['id'] == first['id']
    assert misses == 0
    assert db.query(IntegrationReviewItem).count() == 1
    assert db.query(MoneyTransaction).count() == 0


@pytest.mark.parametrize('voided', [False, True])
def test_changed_pos_order_or_void_is_not_an_exact_retry(db, voided):
    from app.api.integrations_pos_review import order, order_void

    send = order_void if voided else order
    body = dict(order_no='SALE-TEST', external_id='sale-uuid', order_uuid='sale-uuid')
    if voided:
        body['reason'] = 'Fictional correction'
        changed = dict(body, reason='Different correction')
    else:
        line = dict(order_line_id=22, inventory_variant_id='variant-a', sku_code='SKU-A',
                    quantity=2, unit_price=50, line_total=100)
        body['lines'] = [line]
        changed = dict(body, lines=[dict(line, order_line_id=23, sku_code='SKU-B')])
    first = send(body, db, None)
    with pytest.raises(HTTPException) as conflict:
        send(changed, db, None)
    assert conflict.value.status_code == 400
    assert send(body, db, None)['id'] == first['id']
    assert db.query(IntegrationReviewItem).one().financial_effect == 'reference_only'
    assert db.query(MoneyTransaction).count() == 0


@pytest.mark.parametrize('refund', [False, True])
def test_equal_amount_does_not_prove_the_original_posting(db, refund):
    from app.models.entities import FinancialAccount, JournalEntry, JournalLine
    from app.services.integration_linkage_audit_service import accepted_linkage_audit

    body = message(refund)
    db.add(FinancialAccount(id=1, name='Fictional', code='TEST', account_type='ewallet'))
    db.flush()
    cashflow(body, db, None)
    row = db.query(IntegrationReviewItem).one()
    assert accepted_linkage_audit(db)['total_accepted'] == 0
    tx = MoneyTransaction(financial_account_id=1, module='pos', direction=body['direction'],
                          amount=body['amount'], status='posted', reference_no='pos:'+row.source_event_id,
                          linked_record_type=row.source_entity_type, linked_record_id=body['linked_record_id'])
    journal = JournalEntry(source_module='pos', status='posted', reference_no=f'POS-CASH-{row.id}')
    db.add_all([tx, journal])
    db.flush()
    db.add_all([JournalLine(journal_entry_id=journal.id, account_code='A', account_name='A', debit=tx.amount),
                JournalLine(journal_entry_id=journal.id, account_code='B', account_name='B', credit=tx.amount)])
    row.status = 'accepted'
    row.accepted_transaction_id, row.accepted_journal_entry_id = tx.id, journal.id
    db.commit()
    assert accepted_linkage_audit(db)['verified_record_links'] == 1
    for obj, field, wrong, kind in [(tx, 'reference_no', 'OTHER', 'transaction'),
                                    (tx, 'linked_record_id', 999, 'transaction'),
                                    (journal, 'reference_no', 'POS-CASH-999', 'journal')]:
        original = getattr(obj, field)
        setattr(obj, field, wrong)
        db.commit()
        result = accepted_linkage_audit(db)
        assert result['verified_record_links'] == 0 and result['needs_review'] == 1
        assert result['findings'][0]['target_kind'] == kind
        assert result['findings'][0]['review_id'] == row.id
        setattr(obj, field, original)
    journal.is_reversed = True
    db.commit()
    assert accepted_linkage_audit(db)['reversed_targets'] == 1


@pytest.mark.parametrize("legacy", [False, True])
def test_pos_collection_sender_contract_preserves_review_only_order_identity(db, legacy):
    from app.models.entities import FinancialAccount

    db.add(FinancialAccount(id=2, name="Fictional e-wallet", code="GC-SOURCE-TEST",
                            account_type="ewallet", is_active=True, currency="PHP"))
    db.commit()
    # Exact fictional body asserted at the real pay_order -> outbox ->
    # _push_payment_collection entry point in POS test_checkout_settlement_lock.
    body = {
        "transaction_date": "2026-04-19", "direction": "in", "financial_account_id": 2,
        "module": "restaurant", "category": "POS Settlement", "subcategory": "gcash",
        "level3_item": "Order POS-20260419-000001", "amount": 40.0,
        "payment_method": "gcash", "reference_no": "GC-SOURCE-ORDER",
        "counterparty_name": "Walk-in Guest", "notes": "POS gcash settlement for POS-20260419-000001",
        "linked_record_type": "pos_order_payment", "linked_record_id": 1,
        "bir_include": False, "status": "posted", "auto_post_accounting": False,
        "allow_overdraw": True, "external_source": "dedicated_pos_cloud", "external_id": "GC-SOURCE-ORDER",
    }
    if legacy:
        body["linked_record_id"] = None
    first = cashflow(body, db, None)
    assert first["source_event_id"] == first["idempotency_key"] == "pos:cashflow_transaction:GC-SOURCE-ORDER"
    assert first["source_entity_id"] == ("GC-SOURCE-ORDER" if legacy else "1")
    assert first["financial_effect"] == "cash_in" and first["status"] == "ready_for_review"
    assert first["proposed_account_id"] == 2 and first["amount"] == 40
    assert first["accepted_transaction_id"] is None
    assert cashflow(dict(reversed(list(body.items()))), db, None)["id"] == first["id"]

    # Do not silently upgrade an old source under its original receipt key,
    # or let a new receipt be rebound to a different or absent order identity.
    for value in ((1, 3) if legacy else (None, 3)):
        with pytest.raises(HTTPException) as conflict:
            cashflow({**body, "linked_record_id": value}, db, None)
        assert conflict.value.status_code == 400
    assert db.query(IntegrationReviewItem).count() == 1
    assert cashflow(body, db, None)["payload"] == body
    assert db.query(MoneyTransaction).count() == 0
