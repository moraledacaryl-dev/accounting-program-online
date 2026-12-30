"""Private, read-only classification of POS transfer documentary evidence.

A verified shift count is not an event-specific handover. Never certify or
post a transfer from equal balances, independent day counts, or absence of rows.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
from uuid import UUID

from app.models.entities import IntegrationReviewItem, FinancialAccount
from app.models.cash_custody import CashCustodyObservation


def _date(value):
    if not isinstance(value, str):
        raise ValueError()
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError()
    return parsed


def _money(value):
    if isinstance(value, bool):
        raise ValueError()
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0 or amount.quantize(Decimal('.01')) != amount:
        raise ValueError()
    return amount


def _timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError()
    return parsed


def _valid_shift_count(row, account, day):
    try:
        if (row.account_id != account.id or row.account_code != account.code
                or row.active_account_id is not None
                or row.business_date != day or row.closing_business_date != day
                or row.review_decision != 'verified'
                or not row.actor_id or not row.reviewer_id
                or row.actor_id == row.reviewer_id
                or not row.actor_username or not row.reviewer_username
                or row.actor_username == row.reviewer_username
                or not row.staff_id or not row.review_reason):
            return False
        _money(row.opening_amount)
        _money(row.closing_amount)
        return _timestamp(row.opened_at) <= _timestamp(row.closed_at) <= _timestamp(row.reviewed_at)
    except (TypeError, ValueError, InvalidOperation, OverflowError):
        return False


def inspect_transfer_custody(db, review_id):
    """No new access surface. Source/shift evidence only; always held."""
    result = {'state': 'held', 'complete': False, 'receipt': 'unverified',
              'shift_counts': 'unverified', 'transfer_custody': 'unverified',
              'reason': 'invalid_or_missing_transfer_receipt'}
    row = db.get(IntegrationReviewItem, review_id)
    if not row or (row.source_app, row.source_entity_type, row.financial_effect) != (
            'pos', 'cash_transfer', 'reference_only') or row.status not in ('ready_for_review', 'accepted'):
        return result
    try:
        body = json.loads(row.payload_json)
        ext = body['external_id']
        if not isinstance(ext, str) or not ext.startswith('cash-transfer:'):
            raise ValueError()
        stable = str(UUID(ext.split(':', 1)[1]))
        if ext != 'cash-transfer:' + stable:
            raise ValueError()
        if (row.source_event_id != 'pos:cash_transfer:' + ext
                or row.idempotency_key != row.source_event_id
                or row.source_entity_id != ext or row.source_revision != 1
                or row.currency != 'PHP' or body['external_source'] != 'dedicated_pos_cloud'
                or body.get('auto_post_accounting') is not False):
            raise ValueError()
        day = _date(body['transfer_date']).isoformat()
        amount = _money(body['amount'])
        if amount <= 0 or amount != _money(row.amount):
            raise ValueError()
        source, destination = body['from_account_id'], body['to_account_id']
        if type(source) is not int or type(destination) is not int or min(source, destination) <= 0 or source == destination:
            raise ValueError()
        links = json.loads(row.proposed_links_json)
        if (links.get('from_account_id'), links.get('to_account_id'), links.get('transaction_date')) != (source, destination, day):
            raise ValueError()
        if db.query(IntegrationReviewItem.id).filter(
                IntegrationReviewItem.source_app == 'pos',
                IntegrationReviewItem.source_event_id == row.source_event_id).count() != 1:
            raise ValueError()
    except (AttributeError, KeyError, TypeError, ValueError, InvalidOperation, OverflowError):
        return result
    result.update(receipt='documentary_transfer_review', reason='cash_box_scope_unverified')
    accounts = [db.get(FinancialAccount, ident) for ident in (source, destination)]
    if any(not account or not account.is_active or account.currency != 'PHP'
           or account.account_type not in {'cash_drawer', 'petty_cash', 'safe'}
           or not account.requires_physical_count for account in accounts):
        return result
    candidates = []
    for account in accounts:
        rows = db.query(CashCustodyObservation).filter(
            CashCustodyObservation.account_id == account.id,
            CashCustodyObservation.business_date == day).limit(2).all()
        if len(rows) != 1 or not _valid_shift_count(rows[0], account, day):
            result['reason'] = 'missing_or_ambiguous_verified_shift_counts'
            return result
        candidates.append(rows[0])
    if (candidates[0].actor_id == candidates[1].actor_id
            or candidates[0].staff_id == candidates[1].staff_id
            or candidates[0].actor_username == candidates[1].actor_username):
        result['reason'] = 'shift_custodians_not_independent'
        return result
    # Even exact, independently reviewed daily counts cannot identify a
    # particular transfer, exclude other movements, or attest receipt.
    result.update(shift_counts='independent_verified_shift_counts_only',
                  reason='transfer_specific_before_after_and_receipt_missing')
    return result
