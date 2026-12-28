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
