"""Private read-only verification of POS #185 Chiller receipt candidates.

This is not a parent data source, a bank-credit verification, or an approval. A
fresh, authenticated internal caller must bind the producer mapping and canonical
account IDs/codes before this function is eligible. No endpoint is registered.
"""
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.models.entities import FinancialAccount, IntegrationReviewItem, JournalEntry, MoneyTransaction
from app.services.integration_linkage_audit_service import _journal_integrity
from app.services.reception_payment_observation import _normalized_column, _normalized_ref

ZONE = ZoneInfo('Asia/Manila')
PREFIX = 'pos:cashflow_transaction:'
MAX = 1000


def _require(condition):
    if not condition:
        raise ValueError('Chiller source unavailable')


def _keys(obj, keys):
    _require(isinstance(obj, dict) and set(obj) == set(keys.split()))


def _string(value, limit=150):
    _require(isinstance(value, str) and 0 < len(value) <= limit
             and value.isprintable() and value == value.strip())
    return value


def _id(value):
    _require(type(value) is int and 0 < value < 2**63)
    return value


def _cents(value):
    _require(type(value) in (int, float, Decimal))
    amount = Decimal(str(value)) * 100
    _require(amount.is_finite() and 0 < amount <= 10_000_000_000
             and amount == amount.to_integral_value())
    return int(amount)


def _pairs(values):
    obj = dict(values)
    _require(len(obj) == len(values))
    return obj


def _raw(value):
    result = json.loads(value, object_pairs_hook=_pairs, parse_float=Decimal)
    _require(isinstance(result, dict))
    return result


def _stamp(value):
    _require('T' in _string(value, 48))
    stamp = datetime.fromisoformat(value)
    _require(stamp.tzinfo is not None)
    return stamp


def _uuid(value):
    _require(str(UUID(_string(value, 36))) == value)


def _single(db, statement):
    rows = db.scalars(statement.limit(2)).all()
    _require(len(rows) == 1)
    return rows[0]


def _moment():
    return datetime.now(timezone.utc)


def _rows(envelope, day, revision, pin, now):
    _keys(envelope, 'coverage sale_day observed_at mapping_revision mapping_sha256 receipts')
    _require(envelope['coverage'] == 'pos_chiller_settlement_candidates'
             and envelope['sale_day'] == day.isoformat() == now.astimezone(ZONE).date().isoformat()
             and revision == envelope['mapping_revision'] and re.fullmatch(r'[a-zA-Z0-9._-]{1,64}', revision)
             and pin == envelope['mapping_sha256'] and re.fullmatch(r'[0-9a-f]{64}', pin)
             and timedelta(0) <= now - _stamp(envelope['observed_at']) <= timedelta(minutes=2))
    receipts = envelope['receipts']
    _require(isinstance(receipts, list) and 0 < len(receipts) <= MAX)
    seen_ids, seen_orders, seen_uuids, seen_numbers, seen_links, seen_keys = set(), set(), set(), set(), set(), set()
    seen_refs = {}
    for receipt in receipts:
        _keys(receipt, 'order_id order_uuid order_no pos_net_centavos settlements')
        order = _id(receipt['order_id'])
        _uuid(receipt['order_uuid'])
        number = _string(receipt['order_no'])
        _require(order not in seen_orders and receipt['order_uuid'] not in seen_uuids and number not in seen_numbers)
        seen_orders.add(order)
        seen_uuids.add(receipt['order_uuid'])
        seen_numbers.add(number)
        rows = receipt['settlements']
        _require(isinstance(rows, list) and 0 < len(rows) <= MAX)
        original = rows[0]
        _require(isinstance(original, dict) and original.get('direction') == 'in')
        total = 0
        refund_ids = set()
        for index, candidate in enumerate(rows):
            _keys(candidate, 'source_event_id external_id linked_record_type linked_record_id outbox_idempotency_key '
                  'pos_payment_id refund_id financial_account_id reference_no payment_method direction centavos '
                  'transaction_date settlement_business_date')
            ext = _string(candidate['external_id'])
            source = PREFIX + ext
            link = (_string(candidate['linked_record_type']), _id(candidate['linked_record_id']))
            key = _string(candidate['outbox_idempotency_key'])
            ref = _string(candidate['reference_no'])
            method = candidate['payment_method']
            account = _id(candidate['financial_account_id'])
            payment = _id(candidate['pos_payment_id'])
            refund = index > 0
            direction = 'out' if refund else 'in'
            cents = candidate['centavos']
            _require(candidate['source_event_id'] == source and candidate['direction'] == direction
                     and type(cents) is int and 0 < cents <= 10_000_000_000
                     and method in ('cash', 'gcash') and method == original['payment_method']
                     and account == original['financial_account_id'] and source not in seen_ids
                     and link not in seen_links and key not in seen_keys and len(seen_ids) < MAX)
            if refund:
                refund_id = _id(candidate['refund_id'])
                _require(refund_id not in refund_ids)
                refund_ids.add(refund_id)
            else:
                _require(candidate['refund_id'] is None)
            if method == 'cash':
                _require(ext.startswith('cash-movement:') and link[0] == 'pos_cash_movement'
                         and key == f'cash_movement.created:{link[1]}')
                _uuid(ext.removeprefix('cash-movement:'))
                # Cash refunds carry their own receipt number; not the sale reference.
                _require(not refund or ref != original['reference_no'])
            elif refund:
                _require(ext == f'refund-payment:{payment}' and link == ('pos_refund_payment', payment)
                         and key == f'payment.refunded:{payment}')
            else:
                _require(ext == ref and link == ('pos_order_payment', order) and key == f'payment.collected:{payment}')
            normal = ''.join(ch for ch in ref.upper() if ch.isalnum())
            _require(normal and (normal not in seen_refs or
                     (refund and method == 'gcash' and seen_refs[normal] == order and ref == original['reference_no'])))
            seen_refs[normal] = order
            seen_ids.add(source)
            seen_links.add(link)
            seen_keys.add(key)
            if method == 'gcash' and refund:
                instant = _stamp(candidate['transaction_date'])
                _require(instant <= now and instant.astimezone(ZONE).date() == day)
            else:
                _require(candidate['transaction_date'] == day.isoformat())
            _require(candidate['settlement_business_date'] == day.isoformat())
            total += -cents if refund else cents
        _require(type(receipt['pos_net_centavos']) is int and receipt['pos_net_centavos'] == total >= 0)
        yield receipt


def _verify_one(db, candidate, receipt, scope, day, expected_sources, now):
    source = candidate['source_event_id']
    ext = candidate['external_id']
    method, direction = candidate['payment_method'], candidate['direction']
    aid, ident, link = candidate['financial_account_id'], candidate['linked_record_id'], candidate['linked_record_type']
    raw_ref = candidate['reference_no']
    cents = candidate['centavos']
    refund = direction == 'out'
    category = 'POS Drawer' if method == 'cash' else ('POS Refund' if refund else 'POS Settlement')
    subcategory = ('refund' if refund else 'cash_sale') if method == 'cash' else method
    account = db.get(FinancialAccount, aid)
    expected_code = scope[method][aid]
    _require(account and account.is_active is True and account.currency == 'PHP'
             and account.code == expected_code
             and account.account_type == ('cash_drawer' if method == 'cash' else 'ewallet'))
    row = _single(db, select(IntegrationReviewItem).where(
        IntegrationReviewItem.source_app == 'pos', IntegrationReviewItem.source_event_id == source))
    _require(row.status == 'accepted' and row.financial_effect == ('cash_out' if refund else 'cash_in')
             and row.source_revision == 1 and row.source_entity_type == 'cashflow_transaction'
             and row.source_entity_id == str(ident) and row.idempotency_key == source
             and row.currency == 'PHP' and row.proposed_account_id == aid and _cents(row.amount) == cents
             and row.reviewed_by and row.reviewed_at and _stamp(row.reviewed_at) <= now
             and row.rejection_reason is None and not row.accepted_receivable_id and not row.accepted_payable_id)
    raw = _raw(row.payload_json)
    links = _raw(row.proposed_links_json)
    _require(raw.get('external_source') == 'dedicated_pos_cloud' and raw.get('external_id') == ext
             and raw.get('reference_no') == raw_ref and raw.get('linked_record_type') == link
             and type(raw.get('linked_record_id')) is int and raw['linked_record_id'] == ident
             and type(raw.get('financial_account_id')) is int and raw['financial_account_id'] == aid
             and raw.get('direction') == direction and raw.get('payment_method') == method
             and raw.get('transaction_date') == candidate['transaction_date']
             and raw.get('module') == 'restaurant' and raw.get('category') == category
             and raw.get('subcategory') == subcategory and _cents(raw.get('amount')) == cents
             and raw.get('status') == 'posted' and raw.get('auto_post_accounting') is False
             and raw.get('currency', 'PHP') == 'PHP'
             and links.get('category') == category and links.get('subcategory') == subcategory
             and links.get('payment_method') == method and links.get('reference_no') == raw_ref
             and links.get('transaction_date') == candidate['transaction_date'])
    if method == 'gcash' and not refund:
        _require(raw.get('level3_item') == f"Order {receipt['order_no']}")
    # The accepted ledger itself uses the review reference, not the provider
    # reference. The latter is retained in the immutable receiver payload.
    txid = _id(row.accepted_transaction_id)
    tx = _single(db, select(MoneyTransaction).where(MoneyTransaction.id == txid))
    canonical = 'pos:' + source
    _require(tx.module == 'pos' and tx.reference_no == canonical
             and tx.linked_record_type == 'cashflow_transaction' and tx.linked_record_id == ident
             and tx.direction == direction and tx.payment_method == method and _cents(tx.amount) == cents
             and tx.financial_account_id == aid and tx.category == category and tx.subcategory == subcategory
             and tx.transaction_date == day.isoformat() and tx.posted_at == day.isoformat()
             and tx.status == 'posted' and tx.is_reversed is False and tx.reversed_from_id is None
             and tx.external_source is None and tx.external_id is None and not tx.receivable_id and not tx.payable_id)
    _require(_single(db, select(IntegrationReviewItem).where(
        IntegrationReviewItem.accepted_transaction_id == txid)).id == row.id)
    # Never certify an exact source twice (direct ERP, copied review reference,
    # copied original receipt or reversal). This deliberately holds ambiguous
    # raw references rather than making an amount-based assumption.
    # Hold the same conventional case/separator aliases used by Accounting's
    # receipt evidence instead of certifying differently formatted copies.
    # Aliases are conflicts, never an alternate way to match a receipt.
    raw_normalized = _normalized_ref(raw_ref)
    _require(raw_normalized)
    _require(not db.scalars(select(MoneyTransaction.id).where(MoneyTransaction.id != txid, or_(
        MoneyTransaction.reference_no.in_([canonical, raw_ref]),
        _normalized_column(MoneyTransaction.reference_no).in_([_normalized_ref(canonical), raw_normalized]),
        MoneyTransaction.reversed_from_id == txid,
        (MoneyTransaction.external_source == 'dedicated_pos_cloud') &
        ((MoneyTransaction.external_id == ext) |
          ((MoneyTransaction.linked_record_type == link) & (MoneyTransaction.linked_record_id == ident)))
    )).limit(1)).first())
    # A receiver revision or alternate event cannot acknowledge the same POS
    # link. Numeric IDs can overlap between distinct POS tables, so read the
    # original typed payload before deciding. Bound the lookup.
    twins = db.scalars(select(IntegrationReviewItem).where(
        IntegrationReviewItem.source_app == 'pos',
        IntegrationReviewItem.source_entity_type == 'cashflow_transaction',
        IntegrationReviewItem.id != row.id,
        or_(IntegrationReviewItem.source_entity_id == str(ident),
            IntegrationReviewItem.correlation_id == raw_ref,
            _normalized_column(IntegrationReviewItem.correlation_id) == raw_normalized)
    ).limit(MAX + 1)).all()
    _require(len(twins) <= MAX)
    for twin in twins:
        other = _raw(twin.payload_json)
        _require(not (other.get('linked_record_type') == link and other.get('linked_record_id') == ident)
                 and not (twin.source_event_id not in expected_sources and
                          (other.get('reference_no') == raw_ref or
                           _normalized_ref(other.get('reference_no')) == raw_normalized)))
    # Online review acceptance writes an independently posted balancing journal.
    # Cash drawer rows may have none, as the actual receiver does not mandate it.
    journal_id = row.accepted_journal_entry_id
    if method == 'gcash' or journal_id is not None:
        journal_id = _id(journal_id)
        journal = db.get(JournalEntry, journal_id)
        _require(journal and journal.source_module == 'pos' and journal.reference_no == f'POS-CASH-{row.id}'
                 and journal.entry_date == day.isoformat() and journal.reversed_from_id is None
                 and _journal_integrity(journal, expected_amount=Decimal(cents) / 100)[0] == 'verified_record_link'
                 and _single(db, select(IntegrationReviewItem).where(
                     IntegrationReviewItem.accepted_journal_entry_id == journal_id)).id == row.id)
        _require(not db.scalars(select(JournalEntry.id).where(
            JournalEntry.reversed_from_id == journal_id).limit(1)).first())
    return txid


def verify_candidates(db, envelope, *, day: date, mapping_revision: str, mapping_sha256: str, account_scope: dict):
    """Prove only canonical receipt-linked ledger settlement, inside one fresh read.

    Exact approved account IDs/codes and mapping pin are caller-supplied
    configuration, never inferred from the envelope. No public route calls
    this function. Do not publish the result as a full day or bank balance.
    """
    try:
        started = _moment()
        _require(type(day) is date and not db.in_transaction() and not db.new and not db.dirty and not db.deleted)
        _require(isinstance(account_scope, dict) and set(account_scope) == {'cash', 'gcash'})
        account_ids = set()
        for destinations in account_scope.values():
            _require(isinstance(destinations, dict) and len(destinations) <= 20)
            for aid, code in destinations.items():
                _require(_id(aid) not in account_ids)
                _string(code, 80)
                account_ids.add(aid)
        receipts = list(_rows(envelope, day, mapping_revision, mapping_sha256, started))
        sources = {c['source_event_id'] for r in receipts for c in r['settlements']}
        if db.get_bind().dialect.name == 'postgresql':
            connection = db.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
            connection.exec_driver_sql('SET TRANSACTION READ ONLY')
        totals = defaultdict(lambda: {'receipt_count': 0, 'ledger_net_centavos': 0})
        verified_ids = set()
        with db.no_autoflush:
            for receipt in receipts:
                for candidate in receipt['settlements']:
                    txid = _verify_one(db, candidate, receipt, account_scope, day, sources, started)
                    _require(txid not in verified_ids)
                    verified_ids.add(txid)
                method = receipt['settlements'][0]['payment_method']
                totals[method]['receipt_count'] += 1
                totals[method]['ledger_net_centavos'] += receipt['pos_net_centavos']
        observed = _moment()
        _require(observed.astimezone(ZONE).date() == day
                 and timedelta(0) <= observed - _stamp(envelope['observed_at']) <= timedelta(minutes=2))
        return {'coverage': 'matched_chiller_ledger_receipts', 'sale_day': day.isoformat(),
                'observed_at': observed.isoformat(), 'mapping_revision': mapping_revision,
                'mapping_sha256': mapping_sha256,
                'tenders': {method: totals.get(method) for method in ('cash', 'gcash')}}
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, OverflowError, SQLAlchemyError):
        return None
