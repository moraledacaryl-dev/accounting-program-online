"""Private provisional Ice Cream manual receipt evidence, not a complete sales day.

The existing manual Ice Cream lane uses the shared Café Till. Only independent
owner-approved, uniquely mapped manual cash receipts can enter this subtotal.
No endpoint, new flag, ledger write, reconciliation, or day certificate.
"""
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.core.business_clock import business_today
from app.models.entities import IntegrationReviewItem, MoneyTransaction as Tx, TaxonomyNode, User
from app.services import daily_cash_lane as lane
from app.services import reception_payment_observation as payment

CATEGORY = 'ice_cream_sales'
ACCOUNT = 'cafe_till'
MAX_ROWS = 1000


def _require(value):
    if not value:
        raise ValueError('Ice Cream receipt evidence unavailable.')


def _canonical(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def _digest(data):
    return sha256(_canonical(data).encode()).hexdigest()


def configuration_revision(scope):
    """Digest of the complete independently reviewed Daily Cash configuration."""
    return _digest(scope)


def _moment():
    return datetime.now(timezone.utc)


def _instant(value):
    _require(isinstance(value, str) and value == value.strip() and len(value) <= 48 and 'T' in value)
    stamp = datetime.fromisoformat(value)
    _require(stamp.tzinfo is not None)
    return stamp


def _mapping(entry):
    return tuple(entry[k] for k in ('module', 'category', 'bucket', 'item'))


def _row_mapping(row):
    return row.module, row.category, row.subcategory, row.level3_item


def _binding(db, cfg, expected_revision):
    _require(configuration_revision(cfg) == expected_revision and lane.CATEGORY[CATEGORY][2] == 'manual')
    account = lane.account(db, cfg, ACCOUNT)
    _require(account.account_type == 'cash_drawer')
    category = lane.category(db, cfg, CATEGORY)
    mapping = _mapping(category)
    _require(sum(_mapping(entry) == mapping for entry in cfg['categories'].values()) == 1)
    ids = db.scalars(select(TaxonomyNode.id).where(
        TaxonomyNode.module_slug == mapping[0], TaxonomyNode.category == mapping[1],
        TaxonomyNode.bucket == mapping[2], TaxonomyNode.item == mapping[3]).limit(2)).all()
    _require(ids == [category['id']])
    assignments = [
        key for grant in cfg['staff'].values() for key, categories in grant['accounts'].items()
        if CATEGORY in categories
    ]
    _require(assignments and set(assignments) == {ACCOUNT})
    return account, mapping


def _approval(db, cfg, row, meta, account, mapping, day, observed):
    _require(row.external_source == lane.SOURCE and row.financial_account_id == account.id
             and _row_mapping(row) == mapping and meta['category'] == CATEGORY and meta['account'] == ACCOUNT
             and row.payment_method == 'cash' and row.direction == 'in' and row.status == 'approved'
             and row.is_reversed is False and row.reversed_from_id is None and row.posted_at
             and not any((row.linked_record_type, row.linked_record_id, row.receivable_id, row.payable_id,
                          row.journal_entry_id, row.bir_include))
             and set(meta) == {'actor', 'staff', 'account', 'category', 'note', 'pool_adults', 'pool_children'}
             and meta['pool_adults'] is None and meta['pool_children'] is None)
    recorder = db.get(User, lane.positive_id(meta['actor']))
    _require(recorder and recorder.username == row.created_by)
    grant = lane.actor(db, cfg, recorder)
    _require(grant['staff_id'] == lane.checked_text(meta['staff'], 120)
             and CATEGORY in grant['accounts'].get(ACCOUNT, []))
    lane.checked_text(meta['note'], 400)

    review = lane.prior_review(row)
    _require(review and set(review) == {'reviewer', 'reviewer_id', 'reviewed_at', 'reason', 'ice_cream_receipt'}
             and _canonical(review['ice_cream_receipt']) == _canonical(lane.ice_cream_review_snapshot(row)))
    owner = db.get(User, lane.positive_id(review['reviewer_id']))
    _require(owner and owner.id != recorder.id and owner.username != recorder.username
             and owner.username == review['reviewer'] == row.approved_by)
    lane.reviewer(cfg, owner)
    lane.checked_text(review['reason'], 400)
    captured, reviewed = _instant(row.transaction_at), _instant(review['reviewed_at'])
    _require(captured <= reviewed <= observed and business_today(captured) == day.isoformat()
             and business_today(reviewed) == row.posted_at == day.isoformat())
    _require(row.notes.splitlines() == [_canonical(meta), 'Approved: Daily cash review ' + _canonical(review)])

    receipt = row.reference_no
    _require(isinstance(receipt, str) and re.fullmatch(r'[A-Z0-9][A-Z0-9 ._/-]{0,119}', receipt)
             and receipt == receipt.strip() and row.external_id == sha256(receipt.encode()).hexdigest())
    ref = payment._normalized_ref(receipt)
    _require(ref and not lane.duplicate(db, receipt, exclude=row.id)
             and not payment._reference_candidates(db, (receipt,), exclude_tx_id=row.id)
             and not payment._other_observation_candidates(db, (receipt,)))
    # The POS review intake stores its actual payment reference in correlation_id;
    # a normalized twin must hold even before it has posted a ledger row. A linked
    # review item or a post-dated reversal is also conflicting canonical evidence.
    _require(not db.scalars(select(IntegrationReviewItem.id).where(or_(
        payment._normalized_column(IntegrationReviewItem.correlation_id) == ref,
        IntegrationReviewItem.accepted_transaction_id == row.id,
    )).limit(1)).first())
    _require(not db.scalars(select(Tx.id).where(Tx.reversed_from_id == row.id).limit(1)).first())

    cents = Decimal(str(row.amount)) * 100
    _require(cents.is_finite() and 0 < cents <= 999_999_999 and cents == cents.to_integral_value())
    # Internal fingerprint of the guarded ledger row and its original
    # independently checked approval snapshot, not a separate signed register.
    return ref, int(cents), _digest({
        'id': row.id, 'date': row.transaction_date, 'captured_at': row.transaction_at,
        'receipt_sha256': row.external_id, 'account': account.id, 'account_code': account.code,
        'taxonomy': list(mapping), 'centavos': int(cents), 'meta': meta, 'review': review,
        'status': row.status, 'posted_at': row.posted_at, 'created_by': row.created_by,
        'approved_by': row.approved_by,
    })


def read_approved_receipts(db, *, day: date, expected_scope_sha256: str,
                           expected_receipt_set_sha256: str | None = None):
    """Fresh internal evidence only; callers must pin the exact reviewed scope.

    Return the positive subtotal of individually approved, recorded manual cash
    receipts, never a complete sales-day total or a claimed zero. A later read
    may additionally pin the previous receipt set, which rejects any changes.
    Legacy approvals without a contemporaneous checked receipt snapshot hold
    the subtotal; the reader never backfills them from the current ledger.
    A reviewed exclusive original receipt register and POS source exclusion
    remain necessary before this can support a complete parent projection.
    """
    try:
        started = _moment()
        _require(type(day) is date and day.isoformat() == business_today(started)
                 and not db.in_transaction() and not db.new and not db.dirty and not db.deleted
                 and isinstance(expected_scope_sha256, str)
                 and re.fullmatch(r'[0-9a-f]{64}', expected_scope_sha256)
                 and (expected_receipt_set_sha256 is None or
                      isinstance(expected_receipt_set_sha256, str) and
                      re.fullmatch(r'[0-9a-f]{64}', expected_receipt_set_sha256)))
        cfg = lane.config()
        if db.get_bind().dialect.name == 'postgresql':
            connection = db.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
            connection.exec_driver_sql('SET TRANSACTION READ ONLY')
        with db.no_autoflush:
            account, mapping = _binding(db, cfg, expected_scope_sha256)
            exact = and_(*(column == value for column, value in zip(
                (Tx.module, Tx.category, Tx.subcategory, Tx.level3_item), mapping)))
            # Include all Daily Cash rows to find Ice Cream marker/mapping drift,
            # and all exact category ledger rows (even if from another account or
            # source). Unrelated Café receipts need not be exclusive to this till.
            rows = db.scalars(select(Tx).where(Tx.transaction_date == day.isoformat(),
                or_(Tx.external_source == lane.SOURCE, exact)).order_by(Tx.id).limit(MAX_ROWS + 1)).all()
            _require(len(rows) <= MAX_ROWS)
            count, total, receipts, fingerprints = 0, 0, set(), []
            for row in rows:
                meta = lane.row_meta(row) if row.external_source == lane.SOURCE else None
                if meta and meta['category'] != CATEGORY and _row_mapping(row) != mapping:
                    continue
                _require(meta is not None)
                reference, cents, fingerprint = _approval(db, cfg, row, meta, account, mapping, day, started)
                _require(reference not in receipts)
                receipts.add(reference)
                fingerprints.append(fingerprint)
                count += 1
                total += cents
            _require(0 < count <= MAX_ROWS and 0 < total <= 10_000_000_000)
            receipt_set = _digest({'day': day.isoformat(), 'scope': expected_scope_sha256, 'receipts': fingerprints})
            _require(expected_receipt_set_sha256 is None or receipt_set == expected_receipt_set_sha256)
        observed = _moment()
        _require(timedelta(0) <= observed - started <= timedelta(minutes=2)
                 and business_today(observed) == day.isoformat()
                 and configuration_revision(lane.config()) == expected_scope_sha256)
        return {'coverage': 'reviewed_ice_cream_manual_cash_receipts', 'source': lane.SOURCE,
                'business_date': day.isoformat(), 'observed_at': observed.isoformat(),
                'scope_sha256': expected_scope_sha256, 'receipt_set_sha256': receipt_set,
                'receipt_count': count, 'recorded_cash_centavos': total, 'complete': False}
    except (HTTPException, ValueError, TypeError, KeyError, AttributeError, ArithmeticError,
            RecursionError, SQLAlchemyError):
        return None
