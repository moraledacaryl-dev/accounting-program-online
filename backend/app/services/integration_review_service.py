from __future__ import annotations

import json
import math
from decimal import Decimal
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, selectinload

from app.models.entities import FinancialAccount, IntegrationReviewItem, JournalEntry, JournalLine, Payable, Receivable
from app.schemas.cashflow import MoneyTransactionCreate, ReceivableCreate
from app.schemas.integration_review import IntegrationReviewCreate, IntegrationReviewDecision
from app.services.audit_service import record_audit
from app.services import pos_register_receipt as register
from app.services.bir_service import ensure_date_unlocked
from app.services.cashflow_service import FINANCIAL_ACCOUNT_TYPES, create_money_transaction, create_receivable
from app.services.account_mapping_service import resolve_record_accounts
from app.services.payable_adjustment_service import apply_purchase_return_adjustment
from app.services.pos_manual_room_posting_assertion import EVENT as MANUAL_POSTING_EVENT, KIND as MANUAL_POSTING_KIND
from app.services.journal_integrity_service import money, validate_journal
from app.services.expected_delivery_reference import (PRIVATE_TYPES, is_delivery_payload, is_delivery_row, normalize_delivery, same_delivery, preview_delivery, staff_purchase_duplicate)

ALLOWED_EFFECTS = {
    'cash_in', 'cash_out', 'journal_only', 'receivable', 'payable', 'payable_adjustment',
    'folio_charge', 'reference_only', 'settlement',
}
CASH_EFFECTS = {'cash_in', 'cash_out', 'settlement'}
REFERENCE_EFFECTS = {'folio_charge', 'reference_only'}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _actor(username: str | None):
    return SimpleNamespace(id=None, username=username)


def _loads(value):
    if not value:
        return {}
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {}


def _journal_lines(journal: dict) -> list[dict]:
    lines = journal.get('lines') if isinstance(journal, dict) else None
    return lines if isinstance(lines, list) else []


def validate_review_payload(db: Session, payload: IntegrationReviewCreate | dict) -> dict:
    data = payload.model_dump() if hasattr(payload, 'model_dump') else dict(payload or {})
    effect = str(data.get('financial_effect') or '').strip().lower()
    source_app = str(data.get('source_app') or '').strip().lower()
    source_event_id = str(data.get('source_event_id') or '').strip()
    source_entity_type = str(data.get('source_entity_type') or '').strip()
    currency = str(data.get('currency') or 'PHP').strip().upper()
    links = data.get('proposed_links') or {}
    journal = data.get('proposed_journal') or {}
    account_id = data.get('proposed_account_id')

    errors: list[str] = []
    warnings: list[str] = []

    try:
        amount = float(data.get('amount') or 0)
        if not math.isfinite(amount):
            raise ValueError()
    except (ValueError, TypeError, OverflowError):
        amount = 0
        errors.append('amount must be a finite monetary number.')

    if not source_app:
        errors.append('source_app is required.')
    if not source_event_id:
        errors.append('source_event_id is required.')
    if not source_entity_type:
        errors.append('source_entity_type is required.')
    if int(data.get('source_revision') or 0) < 1:
        errors.append('source_revision must be at least 1.')
    if effect not in ALLOWED_EFFECTS:
        errors.append('Unsupported financial effect.')
    if len(currency) != 3 or not currency.isalpha():
        errors.append('currency must be a three-letter ISO code.')

    if effect not in {'journal_only', 'reference_only'} and amount <= 0:
        errors.append('amount must be greater than zero for this financial effect.')

    if effect in CASH_EFFECTS:
        if not account_id:
            # Connected source apps know that cash moved, but they do not own
            # Accounting's cash/bank/GCash account master. Keep the event
            # reviewable and require the reviewer to choose the real account
            # before acceptance/posting.
            warnings.append('Select the actual financial account before posting this cash or settlement event.')
        else:
            account = db.query(FinancialAccount).filter(FinancialAccount.id == int(account_id)).first()
            if not account:
                errors.append('The proposed financial account does not exist.')
            elif not account.is_active:
                errors.append('The proposed financial account is inactive.')
            elif str(account.account_type or '').strip().lower() not in FINANCIAL_ACCOUNT_TYPES:
                errors.append('The proposed financial account is not a cash, safe, bank or e-wallet account.')
            elif str(account.currency or 'PHP').upper() != currency:
                errors.append('The proposed financial account currency does not match the event currency.')

    if effect == 'journal_only':
        lines = _journal_lines(journal)
        if len(lines) < 2:
            errors.append('A journal proposal requires at least two lines.')
        debit_total = Decimal(0)
        credit_total = Decimal(0)
        for index, line in enumerate(lines, start=1):
            if not isinstance(line, dict):
                errors.append(f'Journal line {index} must be an object.')
                continue
            code = str(line.get('account_code') or line.get('code') or '').strip()
            try:
                debit = money(line.get('debit'))
                credit = money(line.get('credit'))
            except ValueError:
                errors.append(f'Journal line {index} requires finite monetary debit and credit values.')
                continue
            if not code:
                errors.append(f'Journal line {index} requires an account code.')
            if debit < 0 or credit < 0:
                errors.append(f'Journal line {index} cannot contain negative debit or credit values.')
            if debit > 0 and credit > 0:
                errors.append(f'Journal line {index} cannot contain both a debit and a credit.')
            if debit == 0 and credit == 0:
                errors.append(f'Journal line {index} must contain a debit or credit amount.')
            debit_total += debit
            credit_total += credit
        if debit_total != credit_total:
            errors.append('Proposed journal debits and credits must balance exactly to four decimal places.')
        if debit_total <= 0:
            errors.append('Proposed journal total must be greater than zero.')
        if amount and round(amount, 2) != round(debit_total, 2):
            warnings.append('Event amount differs from the proposed journal total.')

    if effect == 'receivable' and not str(links.get('counterparty_name') or '').strip():
        errors.append('Receivable effects require proposed_links.counterparty_name.')
    if effect == 'payable' and not str(links.get('supplier_name') or '').strip():
        errors.append('Payable effects require proposed_links.supplier_name.')
    if effect == 'payable_adjustment':
        if source_app != 'inventory':
            errors.append('Payable adjustments are currently supported only for Inventory events.')
        if not str(links.get('supplier_name') or '').strip():
            errors.append('Payable adjustments require proposed_links.supplier_name.')
        if not str(links.get('purchase_order_id') or '').strip():
            errors.append('Payable adjustments require proposed_links.purchase_order_id.')
    if (source_app == 'staff' and source_entity_type == 'Payroll Run'
            and _staff_is_paid_adjustment(_staff_payroll_run(data.get('payload') or {}))):
        if effect != 'reference_only' or amount != 0 or account_id or journal:
            errors.append('Paid payroll adjustment must be zero-value reference evidence; never post full net pay again.')
        # A full revised payroll is not proof of the difference actually paid.
        # Keep the adjustment pending manual reconciliation, including legacy
        # events that used a payable/cash-out effect.
        errors.append('Paid payroll adjustment requires manual difference reconciliation against the original payment.')

    if effect in REFERENCE_EFFECTS:
        if not str(links.get('target_type') or '').strip() or not str(links.get('target_id') or '').strip():
            errors.append('Reference and folio effects require proposed_links.target_type and target_id.')

    return {
        'valid': not errors,
        'errors': errors,
        'warnings': warnings,
        'validated_at': _now_iso(),
    }


def _serialize(row: IntegrationReviewItem, db: Session | None = None, *, close_sender=False) -> dict:
    result = {
        'id': row.id,
        'source_app': row.source_app,
        'source_event_id': row.source_event_id,
        'source_entity_type': row.source_entity_type,
        'source_entity_id': row.source_entity_id,
        'source_revision': row.source_revision,
        'financial_effect': row.financial_effect,
        'amount': float(row.amount or 0),
        'currency': row.currency,
        'proposed_account_id': row.proposed_account_id,
        'proposed_account_name': row.proposed_account.name if row.proposed_account else None,
        'proposed_journal': _loads(row.proposed_journal_json),
        'proposed_links': _loads(row.proposed_links_json),
        'payload': _loads(row.payload_json),
        'validation': _loads(row.validation_json),
        'status': row.status,
        'reviewed_at': row.reviewed_at,
        'reviewed_by': row.reviewed_by,
        'accepted_transaction_id': row.accepted_transaction_id,
        'accepted_journal_entry_id': row.accepted_journal_entry_id,
        'accepted_receivable_id': row.accepted_receivable_id,
        'accepted_payable_id': row.accepted_payable_id,
        'rejection_reason': row.rejection_reason,
        'idempotency_key': row.idempotency_key,
        'correlation_id': row.correlation_id,
        'created_at': row.created_at.isoformat() if row.created_at else None,
    }
    if row.source_entity_type == register.KIND and not close_sender and isinstance(result['payload'], dict):
        result['payload'].pop('close_identity', None)
    if db is not None and is_delivery_row(row):
        result['delivery_reconciliation'] = preview_delivery(db,row)
    return result


def _pos_evidence_replay(existing, payload):
    if payload.source_entity_type == register.KIND:
        if (existing.proposed_account_id != payload.proposed_account_id or existing.amount is None
                or existing.accepted_transaction_id or existing.accepted_journal_entry_id
                or existing.accepted_receivable_id or existing.accepted_payable_id
                or Decimal(str(existing.amount)) != Decimal(str(payload.amount))
                or _loads(existing.proposed_links_json) != payload.proposed_links):
            raise ValueError('POS register close conflicts with the original receipt.')
    # Legacy POS collections use the paper/provider reference as their key.
    # Preserve those keys but never acknowledge different evidence as a retry.
    if (existing.source_app != 'pos' or existing.source_entity_type != payload.source_entity_type
            or existing.source_event_id != payload.source_event_id
            or existing.source_revision != payload.source_revision
            or existing.source_entity_id != payload.source_entity_id
            or existing.financial_effect != payload.financial_effect
            or existing.currency != payload.currency
            or json.dumps(_loads(existing.payload_json), sort_keys=True) != json.dumps(payload.payload, sort_keys=True)):
        if payload.source_entity_type == register.KIND:
            raise ValueError('POS register close evidence changed. Review the original count.')
        if payload.source_entity_type in {'room_charge', MANUAL_POSTING_KIND}:
            raise ValueError('POS room-charge evidence changed. Review the original record.')
        if payload.source_entity_type == 'cash_transfer':
            raise ValueError('POS transfer evidence changed. Review the original record.')
        if payload.source_entity_type != 'cashflow_transaction':
            raise ValueError('POS order or void evidence changed. Review the original record.')
        raise ValueError('POS receipt or refund evidence changed. Review the original record.')
    return _serialize(existing, close_sender=payload.source_entity_type == register.KIND)


# Inventory's actual POS-consumption outbox emits one immutable source event
# at revision 1. A changed cost or source must never be acknowledged as the
# original journal, even when a sender repeats an existing idempotency key.
_INVENTORY_COGS_EVENTS = frozenset({'inventory.pos_sale_consumed', 'inventory.pos_sale_reversed'})


def _inventory_cogs_evidence(source_app, payload):
    return (str(source_app).strip().lower() == 'inventory'
            and isinstance(payload, dict)
            and isinstance(payload.get('event_type'), str)
            and payload['event_type'] in _INVENTORY_COGS_EVENTS)


def _inventory_cogs_row(row):
    return _inventory_cogs_evidence(row.source_app, _loads(row.payload_json))


def _inventory_cogs_replay(existing, payload):
    if (not _inventory_cogs_row(existing)
            or not _inventory_cogs_evidence(payload.source_app, payload.payload)
            or existing.source_entity_type != payload.source_entity_type
            or existing.source_event_id != payload.source_event_id
            or existing.source_revision != payload.source_revision
            or existing.source_entity_id != payload.source_entity_id
            or existing.financial_effect != payload.financial_effect
            or existing.proposed_account_id != payload.proposed_account_id
            or existing.currency != payload.currency.upper()
            or existing.correlation_id != payload.correlation_id
            or Decimal(str(existing.amount)) != Decimal(str(payload.amount))
            or _loads(existing.proposed_links_json) != (payload.proposed_links or {})
            or json.dumps(_loads(existing.payload_json), sort_keys=True) != json.dumps(payload.payload, sort_keys=True)):
        raise ValueError('Inventory POS cost evidence changed. Review the original stock document and journal.')
    # Do not replace the stored journal proposal with one rederived from changed
    # current account mappings. The original review/posted journal is authoritative.
    return _serialize(existing)


def create_review_item(db: Session, payload: IntegrationReviewCreate, *, trusted_manual_posting_assertion=False, register_sender=None):
    close = None
    if ((payload.source_app.strip().lower() == 'pos' and payload.source_entity_type == register.KIND)
            or payload.source_event_id.startswith((register.PREFIX, register.UUID_PREFIX))
            or (payload.idempotency_key or '').startswith((register.PREFIX, register.UUID_PREFIX))):
        close = register.intake(db, payload, register_sender)
    manual_prefix = 'pos:' + MANUAL_POSTING_KIND + ':'
    if (payload.source_entity_type == MANUAL_POSTING_KIND
            or payload.payload.get('event_type') == MANUAL_POSTING_EVENT
            or payload.source_event_id.startswith(manual_prefix)
            or (payload.idempotency_key or '').startswith(manual_prefix)):
        if (not trusted_manual_posting_assertion or payload.source_app != 'pos'
                or payload.source_entity_type != MANUAL_POSTING_KIND
                or payload.financial_effect != 'reference_only'
                or payload.amount != 0 or payload.proposed_account_id or payload.proposed_journal):
            raise ValueError('Manual posting assertions require the authenticated review-only POS adapter.')
    private_delivery = is_delivery_payload(payload)
    if private_delivery:
        payload = normalize_delivery(payload)
    validation = validate_review_payload(db, payload)
    source_app = payload.source_app.strip().lower()
    pos_evidence = source_app == 'pos' and payload.source_entity_type in {
        'cashflow_transaction', 'cash_transfer', 'order_finalized', 'order_voided', 'room_charge', MANUAL_POSTING_KIND, register.KIND,
    }
    inventory_cogs = _inventory_cogs_evidence(source_app, payload.payload)
    key = payload.idempotency_key or f'{source_app}:{payload.source_event_id}:{payload.source_revision}'
    existing = db.query(IntegrationReviewItem).filter(IntegrationReviewItem.idempotency_key == key).first()
    if existing:
        if inventory_cogs or _inventory_cogs_row(existing):
            return _inventory_cogs_replay(existing, payload)
        if existing.source_entity_type == MANUAL_POSTING_KIND and not trusted_manual_posting_assertion:
            raise ValueError('Reserved manual posting assertion identity.')
        if pos_evidence:
            return _pos_evidence_replay(existing, payload)
        if private_delivery and not same_delivery(existing,payload):
            raise ValueError('Expected-delivery receipt identity was reused with different evidence.')
        if is_delivery_row(existing) and not private_delivery:
            raise ValueError('Reserved expected-delivery identity.')
        return _serialize(existing,db if private_delivery else None)

    if private_delivery and staff_purchase_duplicate(db,payload):
        raise ValueError('Staff purchase receipt/payment reference already belongs to another review; investigate before resubmitting.')
    source_match = db.query(IntegrationReviewItem).filter(
        IntegrationReviewItem.source_app == source_app,
        IntegrationReviewItem.source_event_id == payload.source_event_id,
    ).order_by(IntegrationReviewItem.source_revision.desc()).first()
    if source_match and (inventory_cogs or _inventory_cogs_row(source_match)):
        raise ValueError('Inventory POS cost source already exists; use its exact original event and key.')
    if inventory_cogs and payload.source_revision != 1:
        raise ValueError('Inventory POS cost source events are immutable at revision 1.')
    if source_match and int(payload.source_revision) <= int(source_match.source_revision):
        raise ValueError('source_revision must be newer than the latest received revision.')

    row = IntegrationReviewItem(
        source_app=source_app,
        source_event_id=payload.source_event_id,
        source_entity_type=payload.source_entity_type,
        source_entity_id=payload.source_entity_id,
        source_revision=payload.source_revision,
        financial_effect=payload.financial_effect,
        amount=payload.amount,
        currency=payload.currency.upper(),
        proposed_account_id=payload.proposed_account_id,
        proposed_journal_json=json.dumps(payload.proposed_journal or {}),
        proposed_links_json=json.dumps(payload.proposed_links or {}),
        payload_json=json.dumps(payload.payload or {}),
        validation_json=json.dumps(validation),
        status='ready_for_review' if validation['valid'] else 'validation_failed',
        idempotency_key=key,
        correlation_id=payload.correlation_id,
    )
    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        winner = db.query(IntegrationReviewItem).filter(IntegrationReviewItem.idempotency_key == key).first()
        if inventory_cogs or (winner is not None and _inventory_cogs_row(winner)):
            if winner is not None:
                return _inventory_cogs_replay(winner, payload)
            if db.query(IntegrationReviewItem.id).filter_by(source_app=source_app,
                    source_event_id=payload.source_event_id, source_revision=payload.source_revision).first():
                raise ValueError('Inventory POS cost source already exists with a different key.') from None
        if pos_evidence:
            winner = db.query(IntegrationReviewItem).filter(IntegrationReviewItem.idempotency_key == key).first()
            if winner:
                return _pos_evidence_replay(winner, payload)
            if close and db.query(IntegrationReviewItem.id).filter_by(
                    source_app='pos', source_event_id=payload.source_event_id, source_revision=1).first():
                raise ValueError('Register shift already has different close evidence.') from None
        if private_delivery:
            existing = db.query(IntegrationReviewItem).filter(IntegrationReviewItem.idempotency_key == key).first()
            if existing and same_delivery(existing,payload):
                return _serialize(existing,db)
            raise ValueError('Expected-delivery identity conflicts with existing receipt evidence.') from None
        raise
    record_audit(
        db,
        entity_type='integration_review_item',
        entity_id=row.id,
        action='intake_validated' if validation['valid'] else 'intake_validation_failed',
        user=register_sender if close else None,
        after={'status': row.status, 'validation': validation, **({'register_close': close} if close else {})},
        source_app=source_app,
        correlation_id=payload.correlation_id,
    )
    db.commit()
    db.refresh(row)
    return _serialize(row,db if private_delivery else None, close_sender=close is not None)


def _staff_payroll_approval_has_paid_partner(db: Session, row: IntegrationReviewItem) -> bool:
    if row.source_app != 'staff' or not str(row.source_event_id or '').endswith(':Approved'):
        return False
    return db.query(IntegrationReviewItem.id).filter(
        IntegrationReviewItem.source_app == 'staff',
        IntegrationReviewItem.source_entity_id == row.source_entity_id,
        IntegrationReviewItem.source_event_id.endswith(':Paid'),
    ).first() is not None


def _staff_payroll_run(payload: dict) -> dict:
    run = payload.get('run') if isinstance(payload, dict) else None
    if not isinstance(run, dict):
        nested = payload.get('payload') if isinstance(payload, dict) else None
        run = nested.get('run') if isinstance(nested, dict) else None
    return run if isinstance(run, dict) else {}


def _staff_is_paid_adjustment(run: dict) -> bool:
    return str(run.get('revision_treatment') or '').strip().lower() == 'adjust_paid'


def _staff_payroll_revision_of(row: IntegrationReviewItem) -> int | None:
    if row.source_app != 'staff' or not str(row.source_event_id or '').endswith(':Paid'):
        return None
    run = _staff_payroll_run(_loads(row.payload_json))
    # A difference-only adjustment is not a replacement payment. A reference
    # carries evidence, never authority to suppress an earlier real cash-out.
    # Hold legacy malformed cash-out adjustments as well (see validation).
    if getattr(row, 'financial_effect', None) == 'reference_only' or _staff_is_paid_adjustment(run):
        return None
    try:
        revision_of = int((run or {}).get('revision_of_run_id') or 0)
    except (TypeError, ValueError):
        return None
    return revision_of or None


def _staff_payroll_superseded_paid_ids(rows: list[IntegrationReviewItem]) -> set[str]:
    return {
        str(revision_of)
        for row in rows
        if (revision_of := _staff_payroll_revision_of(row)) is not None
    }


def _visible_review_query(db: Session, *, status=None, source_app=None, financial_effect=None, q=None, include_private_deliveries=True):
    """Apply source filters and Staff lifecycle visibility *before* pagination.

    A query-level exclusion prevents hidden Approved / superseded Paid rows
    from consuming page slots or corrupting the reported filtered total.
    """
    query = db.query(IntegrationReviewItem)
    if not include_private_deliveries:
        query = query.filter(~IntegrationReviewItem.source_entity_type.in_(PRIVATE_TYPES | {MANUAL_POSTING_KIND}), IntegrationReviewItem.source_app != 'staff')
    if status:
        query = query.filter(IntegrationReviewItem.status == status)
    if source_app:
        query = query.filter(IntegrationReviewItem.source_app == source_app)
    if financial_effect:
        query = query.filter(IntegrationReviewItem.financial_effect == financial_effect)
    if q:
        like = f'%{q}%'
        query = query.filter(
            IntegrationReviewItem.source_event_id.ilike(like)
            | IntegrationReviewItem.source_entity_id.ilike(like)
            | IntegrationReviewItem.payload_json.ilike(like)
        )

    paid = aliased(IntegrationReviewItem)
    partnered_approved = (
        (IntegrationReviewItem.source_app == 'staff')
        & IntegrationReviewItem.source_event_id.endswith(':Approved')
        & db.query(paid.id).filter(
            paid.source_app == 'staff',
            paid.source_entity_id == IntegrationReviewItem.source_entity_id,
            paid.source_event_id.endswith(':Paid'),
        ).exists()
    )
    # Revision lineage is carried in the Staff payload, not a standalone column.
    # Look up only Paid events once; use their source entity IDs to exclude old
    # Paid items while preserving them in the underlying immutable history.
    paid_rows = db.query(IntegrationReviewItem).filter(
        IntegrationReviewItem.source_app == 'staff',
        IntegrationReviewItem.source_event_id.endswith(':Paid'),
    ).all()
    superseded = _staff_payroll_superseded_paid_ids(paid_rows)
    query = query.filter(~partnered_approved)
    if superseded:
        query = query.filter(~(
            (IntegrationReviewItem.source_app == 'staff')
            & IntegrationReviewItem.source_event_id.endswith(':Paid')
            & IntegrationReviewItem.source_entity_id.in_(superseded)
        ))
    return query


def actionable_review_count(db: Session, *, include_private_deliveries=True) -> int:
    """Count the same pending rows a reviewer can actually open in the queue."""
    return _visible_review_query(db, include_private_deliveries=include_private_deliveries).filter(
        IntegrationReviewItem.status.in_(['ready_for_review', 'validation_failed'])
    ).count()


def paginated_review_items(
    db: Session, *, status=None, source_app=None, financial_effect=None,
    q=None, page: int = 1, page_size: int = 25, include_private_deliveries=True,
):
    """Page actual visible rows in stable descending ID order; read only."""
    if page < 1 or page_size < 1 or page_size > 100:
        raise ValueError('Invalid page or page_size.')
    base = _visible_review_query(
        db, status=status, source_app=source_app,
        financial_effect=financial_effect, q=q, include_private_deliveries=include_private_deliveries,
    )
    total = base.count()
    rows = (
        base.options(selectinload(IntegrationReviewItem.proposed_account))
        .order_by(IntegrationReviewItem.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return {
        'items': [_serialize(row,db) for row in rows],
        'page': page,
        'page_size': page_size,
        'total': total,
        'total_pages': (total + page_size - 1) // page_size,
        'has_previous': page > 1 and total > 0,
        'has_next': page * page_size < total,
        'ordering': 'newest_first',
    }


def list_review_items(db: Session, *, status=None, source_app=None, financial_effect=None, q=None, limit=200, include_private_deliveries=True):
    """Legacy list response retained for API consumers, with correct visibility."""
    base = _visible_review_query(
        db, status=status, source_app=source_app,
        financial_effect=financial_effect, q=q, include_private_deliveries=include_private_deliveries,
    )
    rows = (
        base.options(selectinload(IntegrationReviewItem.proposed_account))
        .order_by(IntegrationReviewItem.id.desc())
        .limit(limit)
        .all()
    )
    return [_serialize(row,db) for row in rows]


# This view describes records RECEIVED by Accounting. Without producer-side
# watermarks/heartbeats, it cannot diagnose lost or unreceived events.
EXPECTED_INTEGRATION_SOURCES = ('pos', 'inventory', 'staff', 'operations', 'beds24')


def _evidence_timestamp(value):
    if value is None or value == '':
        return None
    if isinstance(value, datetime):
        aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return aware.astimezone(timezone.utc).isoformat()
    return str(value)


def _review_age_timestamp(value):
    """Return a comparable UTC instant, or None when source time is unusable."""
    if value is None or value == '':
        return None
    try:
        instant = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return (instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def delivery_evidence(rows, *, now=None) -> dict:
    """Read-only raw intake evidence; includes hidden Staff revision history.

    No source transport health, delivery-attempt or sender-side count is inferred.
    The records remain distinct from the user-facing filtered review queue.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=7)
    sources = {name: {
        'source_app': name, 'received_records': 0, 'distinct_source_events': 0,
        'multi_revision_events': 0, 'last_received_at': None,
        'last_reviewed_at': None, 'validation_failed': 0, 'ready_for_review': 0,
        'rejected': 0, 'accepted': 0, 'accepted_with_direct_link': 0,
        'accepted_without_direct_link': 0,
        'sender_connectivity': 'unverified',
        'unreceived_events': None,
        'duplicate_delivery_attempts': None,
        'pending_over_7d': 0, 'pending_age_unknown': 0,
        'oldest_pending_at': None,
    } for name in EXPECTED_INTEGRATION_SOURCES}
    revisions = {}
    for row in rows:
        source = str(getattr(row, 'source_app', None) or 'unspecified').strip().lower() or 'unspecified'
        group = sources.setdefault(source, {
            'source_app': source, 'received_records': 0, 'distinct_source_events': 0,
            'multi_revision_events': 0, 'last_received_at': None,
            'last_reviewed_at': None, 'validation_failed': 0, 'ready_for_review': 0,
            'rejected': 0, 'accepted': 0, 'accepted_with_direct_link': 0,
            'accepted_without_direct_link': 0,
            'sender_connectivity': 'unverified',
            'unreceived_events': None, 'duplicate_delivery_attempts': None,
            'pending_over_7d': 0, 'pending_age_unknown': 0,
            'oldest_pending_at': None,
        })
        group['received_records'] += 1
        status = str(getattr(row, 'status', None) or '')
        if status in ('validation_failed', 'ready_for_review', 'rejected', 'accepted'):
            group[status] += 1
        if status in ('validation_failed', 'ready_for_review'):
            instant = _review_age_timestamp(getattr(row, 'created_at', None))
            if instant is None:
                group['pending_age_unknown'] += 1
            else:
                if instant < cutoff:
                    group['pending_over_7d'] += 1
                oldest = group['oldest_pending_at']
                when = instant.isoformat()
                if oldest is None or when < oldest:
                    group['oldest_pending_at'] = when
        received = _evidence_timestamp(getattr(row, 'created_at', None))
        reviewed = _evidence_timestamp(getattr(row, 'reviewed_at', None))
        if received and (not group['last_received_at'] or received > group['last_received_at']):
            group['last_received_at'] = received
        if reviewed and (not group['last_reviewed_at'] or reviewed > group['last_reviewed_at']):
            group['last_reviewed_at'] = reviewed
        if status == 'accepted':
            linked = any(getattr(row, name, None) is not None for name in (
                'accepted_transaction_id', 'accepted_journal_entry_id',
                'accepted_receivable_id', 'accepted_payable_id',
            ))
            group['accepted_with_direct_link' if linked else 'accepted_without_direct_link'] += 1
        event_id = getattr(row, 'source_event_id', None)
        if event_id:
            revisions.setdefault(source, {}).setdefault(str(event_id), set()).add(
                int(getattr(row, 'source_revision', None) or 1)
            )
    for source, group in sources.items():
        by_event = revisions.get(source, {})
        group['distinct_source_events'] = len(by_event)
        group['multi_revision_events'] = sum(len(versions) > 1 for versions in by_event.values())
    return {
        'scope': 'accounting_retained_intake_only',
        'source_coverage': 'Not a transport health check: missing/unreceived events and duplicate delivery attempts are unknown without source-side evidence.',
        'sources': [sources[key] for key in sorted(sources)],
    }


def summary(db: Session, *, include_private_deliveries=True):
    query=db.query(IntegrationReviewItem)
    if not include_private_deliveries:
        query=query.filter(~IntegrationReviewItem.source_entity_type.in_(PRIVATE_TYPES | {MANUAL_POSTING_KIND}), IntegrationReviewItem.source_app != 'staff')
    rows=query.all()
    superseded_paid_ids = _staff_payroll_superseded_paid_ids(rows)
    # Resolve Approved/Paid partners from one snapshot, avoiding per-row SQL.
    paid_staff_entity_ids = {
        row.source_entity_id for row in rows
        if row.source_app == 'staff'
        and str(row.source_event_id or '').endswith(':Paid')
    }
    visible = [
        row
        for row in rows
        if not (
            row.source_app == 'staff'
            and str(row.source_event_id or '').endswith(':Approved')
            and row.source_entity_id in paid_staff_entity_ids
        )
        and not (
            row.source_app == 'staff'
            and str(row.source_event_id or '').endswith(':Paid')
            and str(row.source_entity_id or '') in superseded_paid_ids
        )
    ]
    by_status: dict[str, int] = {}
    by_source: dict[str, dict] = {}
    for row in visible:
        source = str(row.source_app or 'unspecified').strip().lower() or 'unspecified'
        status = str(row.status or 'unknown')
        by_status[status] = by_status.get(status, 0) + 1
        group = by_source.setdefault(source, {
            'total': 0,
            'needs_review': 0,
            'validation_failed': 0,
            'accepted': 0,
            'by_status': {},
        })
        group['total'] += 1
        group['by_status'][status] = group['by_status'].get(status, 0) + 1
        if status in {'ready_for_review', 'validation_failed'}:
            group['needs_review'] += 1
        if status == 'validation_failed':
            group['validation_failed'] += 1
        if status == 'accepted':
            group['accepted'] += 1
    return {
        'total': sum(by_status.values()),
        'by_status': by_status,
        'needs_review': by_status.get('ready_for_review', 0) + by_status.get('validation_failed', 0),
        # Intake history only. Zero events is NOT evidence that a source is healthy,
        # connected or syncing; integration transport health is a separate check.
        'by_source': dict(sorted(by_source.items())),
        'source_coverage_note': 'Received Accounting review events only; not a live connectivity or delivery guarantee.',
        'delivery_evidence': delivery_evidence(rows),
    }


def get_item(db: Session, item_id: int):
    row = db.query(IntegrationReviewItem).options(selectinload(IntegrationReviewItem.proposed_account)).filter(IntegrationReviewItem.id == item_id).first()
    if not row:
        raise ValueError('Review item not found.')
    return row


def _locked_item(db: Session, item_id: int, *, strict_accept=False):
    row = (
        db.query(IntegrationReviewItem)
        .filter(IntegrationReviewItem.id == int(item_id))
        .populate_existing()
        .with_for_update()
        .first()
    )
    if not row:
        raise ValueError('Review item not found.')
    if row.source_entity_type == register.KIND or (row.idempotency_key or '').startswith(register.UUID_PREFIX):
        if not (strict_accept and row.source_app == "pos" and row.source_entity_type == register.KIND):
            register.guard_review(row)
    return row


def _cash_posting_account(db: Session, account_id: int | None, currency: str) -> FinancialAccount:
    """Check the actual selected account at posting time, not just intake.

    Proposed source accounts may have been deactivated or retyped between
    receipt and authorized review. No fallback to an arbitrary cash account.
    """
    account = db.query(FinancialAccount).filter(FinancialAccount.id == int(account_id)).first() if account_id else None
    if not account or not account.is_active:
        raise ValueError('An active financial account is required.')
    if str(account.account_type or '').strip().lower() not in FINANCIAL_ACCOUNT_TYPES:
        raise ValueError('A monetary cash, safe, bank or e-wallet account is required.')
    if str(account.currency or 'PHP').upper() != str(currency or 'PHP').upper():
        raise ValueError('Financial account currency does not match the event currency.')
    return account


def _positive_pos_room_charge_amount(payload: dict, fallback_amount: float) -> float:
    """Legacy negative POS room-charge review events cannot create receivables.

    A negative amount is an adjustment/reversal lead, not a new guest claim;
    it requires an independently approved original-charge reconciliation.
    """
    raw = payload.get('gross_amount')
    try:
        amount = float(raw if raw is not None else fallback_amount)
    except (TypeError, ValueError, OverflowError):
        raise ValueError('The POS room-charge amount is invalid.') from None
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError('POS room-charge reversals require documentary review; no new receivable may be posted.')
    return amount


def _current_validation(db: Session, row: IntegrationReviewItem, *, selected_account_id: int | None = None) -> dict:
    payload = {
        'source_app': row.source_app,
        'source_event_id': row.source_event_id,
        'source_entity_type': row.source_entity_type,
        'source_entity_id': row.source_entity_id,
        'source_revision': row.source_revision,
        'financial_effect': row.financial_effect,
        'amount': row.amount,
        'currency': row.currency,
        'proposed_account_id': selected_account_id if selected_account_id is not None else row.proposed_account_id,
        'proposed_journal': _loads(row.proposed_journal_json),
        'proposed_links': _loads(row.proposed_links_json),
        'payload': _loads(row.payload_json),
    }
    return validate_review_payload(db, payload)


def accept_item(db: Session, item_id: int, decision: IntegrationReviewDecision, username: str | None, *, reviewer=None):
    row = _locked_item(db, item_id, strict_accept=True)
    if row.source_entity_type == MANUAL_POSTING_KIND:
        raise ValueError('Manual posting assertion remains unverified until authoritative provider evidence is reconciled.')
    if row.status == 'accepted':
        if row.source_entity_type == register.KIND and register.is_strict(row):
            raise ValueError('This register close already has its recorded independent decision.')
        return _serialize(row,db if is_delivery_row(row) else None)
    if row.status != 'ready_for_review':
        raise ValueError('Only validated items ready for review can be accepted.')

    close = None
    if row.source_app == 'pos' and row.source_entity_type == register.KIND:
        close = register.decision(db, row, decision, reviewer, username)

    if is_delivery_row(row):
        if row.financial_effect != 'reference_only' or row.amount != 0 or row.proposed_account_id:
            raise ValueError('Invalid expected-delivery reference; no financial posting permitted.')
        if decision.account_id or decision.actual_amount_paid is not None:
            raise ValueError('Delivery reconciliation cannot specify a new account or cash amount.')
        result = preview_delivery(db,row,lock=True)
        if not result.get('can_link'):
            raise ValueError(result['message'])
        if result.get('original_payable_id') is not None:
            if decision.original_payable_id != result['original_payable_id'] or decision.original_payment_id is not None:
                raise ValueError('Confirm the exact existing source-linked supplier payable shown in the review.')
        elif decision.original_payment_id != result.get('original_transaction_id') or decision.original_payable_id is not None:
            raise ValueError('Confirm the exact original Accounting payment shown in the review.')
        status={'matched_cod_payment':'linked_cod_payment','matched_cod_receipt':'linked_cod_receipt',
                'matched_staff_reimbursement':'linked_staff_reimbursement',
                'matched_staff_supplier_payable':'linked_staff_supplier_payable'}.get(result.get('status'),'linked_original_payment')
        result={**result,'status':status,'can_link':False,'review_note':decision.notes}
        validation=_loads(row.validation_json)
        row.validation_json=json.dumps({**validation,'result':'reference_linked','delivery_reconciliation':result})
        row.status='accepted'
        row.reviewed_by=username
        row.reviewed_at=_now_iso()
        row.rejection_reason=None
        db.add(row); db.flush()
        record_audit(db,entity_type='integration_review_item',entity_id=row.id,
                     action='original_prepaid_payment_linked' if status=='linked_original_payment' else 'existing_accounting_reference_linked',user=_actor(username),
                     after={'original_transaction_id':result.get('original_transaction_id'),
                            'original_payable_id':result.get('original_payable_id'),
                            'accepted_value':result['accepted_value'],'financial_effect':'reference_only'},
                     source_app=row.source_app,correlation_id=row.correlation_id)
        db.commit(); db.refresh(row)
        return _serialize(row,db)

    if decision.original_payment_id is not None or decision.original_payable_id is not None:
        raise ValueError('Existing accounting references are supported only for designated private review events.')

    # Reviewers may replace an outdated source-proposed cash account.
    # Validate the actual reviewer selection before any financial posting.
    validation = _current_validation(
        db, row,
        selected_account_id=decision.account_id if row.financial_effect in CASH_EFFECTS else None,
    )
    row.validation_json = json.dumps(validation)
    if not validation['valid']:
        row.status = 'validation_failed'
        db.add(row)
        db.commit()
        raise ValueError('; '.join(validation['errors']))

    transaction_date = (decision.transaction_date or '').strip()
    if not transaction_date:
        raise ValueError('transaction_date is required for acceptance.')
    ensure_date_unlocked(db, transaction_date, scope='bir', action='accept connected-app financial event')

    links = _loads(row.proposed_links_json)
    source = f'{row.source_app}:{row.source_event_id}'
    effect = row.financial_effect
    payable_adjustment_result = None

    if decision.actual_amount_paid is not None and not (row.source_app == 'staff' and row.source_event_id.endswith(':Paid') and effect == 'cash_out'):
        raise ValueError('actual_amount_paid is supported only for Staff & Payroll paid cash-out events.')

    is_staff_payroll_paid = row.source_app == 'staff' and row.source_event_id.endswith(':Paid') and effect == 'cash_out'

    if is_staff_payroll_paid:
        # A later Staff Paid revision replaces this run as the authoritative
        # payroll for the period. Never let a hidden superseded row be posted
        # directly by ID as an additional cash disbursement.
        paid_rows = db.query(IntegrationReviewItem).filter(
            IntegrationReviewItem.source_app == 'staff',
            IntegrationReviewItem.source_event_id.endswith(':Paid'),
        ).all()
        if str(row.source_entity_id or '') in _staff_payroll_superseded_paid_ids(paid_rows):
            raise ValueError('This payroll payment was superseded by a paid revision and cannot be accepted as a separate cash disbursement.')

        account_id = decision.account_id or row.proposed_account_id
        account = _cash_posting_account(db, account_id, row.currency)

        source_amount = round(float(row.amount or 0), 2)
        actual_amount = round(float(decision.actual_amount_paid), 2) if decision.actual_amount_paid is not None else source_amount
        if actual_amount < source_amount:
            raise ValueError('Actual payroll payment cannot be below exact net pay. Record an underpayment as an outstanding payroll payable instead.')
        rounding_difference = round(actual_amount - source_amount, 2)

        approval = db.query(IntegrationReviewItem).filter(
            IntegrationReviewItem.source_app == 'staff',
            IntegrationReviewItem.source_entity_id == row.source_entity_id,
            IntegrationReviewItem.source_event_id.endswith(':Approved'),
        ).order_by(IntegrationReviewItem.source_revision.desc()).with_for_update().first()

        payable = None
        if approval and approval.status == 'accepted' and approval.accepted_payable_id:
            payable = db.get(Payable, int(approval.accepted_payable_id))
        elif approval and approval.status == 'ready_for_review':
            approval_links = _loads(approval.proposed_links_json)
            payable = Payable(
                source_type=approval.source_entity_type,
                source_id=int(approval.source_entity_id) if str(approval.source_entity_id or '').isdigit() else None,
                supplier_name=approval_links.get('supplier_name') or approval_links.get('counterparty_name') or 'Employees',
                payable_type=approval_links.get('payable_type') or 'payroll',
                bill_date=transaction_date,
                due_date=approval_links.get('due_date'),
                gross_amount=source_amount,
                amount_paid=0,
                balance_due=source_amount,
                status='open',
                notes=f'Payroll liability from staff:{approval.source_event_id}',
            )
            db.add(payable)
            db.flush()
            approval.accepted_payable_id = payable.id
            approval.status = 'accepted'
            approval.reviewed_by = username
            approval.reviewed_at = _now_iso()
            approval.rejection_reason = None
            db.add(approval)
        elif approval:
            raise ValueError(f'Matching payroll approval is not ready for settlement (status: {approval.status}).')
        else:
            raise ValueError('Matching payroll approval event was not found; payroll payment cannot be posted without its liability.')

        if not payable or round(float(payable.balance_due or 0), 2) < source_amount:
            raise ValueError('Matching payroll payable is missing or does not have the exact net pay outstanding.')

        base_notes = decision.notes or f'Payroll settlement from {source}'
        exact_tx = create_money_transaction(
            db,
            MoneyTransactionCreate(
                transaction_date=transaction_date,
                direction='out',
                financial_account_id=account.id,
                module='staff',
                category='Payroll',
                subcategory='Net Pay',
                amount=source_amount,
                payment_method=decision.payment_method or links.get('payment_method') or 'other',
                reference_no=source,
                counterparty_name=links.get('counterparty_name') or 'Employees',
                notes=f'{base_notes} | Exact payroll liability: {source_amount:.2f}.',
                linked_record_type=row.source_entity_type,
                linked_record_id=int(row.source_entity_id) if str(row.source_entity_id or '').isdigit() else None,
                payable_id=payable.id,
                status='posted',
            ),
            username=username,
            commit=False,
        )
        row.accepted_transaction_id = exact_tx['id']

        rounding_tx_id = None
        if rounding_difference > 0:
            rounding_tx = create_money_transaction(
                db,
                MoneyTransactionCreate(
                    transaction_date=transaction_date,
                    direction='out',
                    financial_account_id=account.id,
                    module='staff',
                    category='Payroll',
                    subcategory='Rounding',
                    level3_item='Payroll rounding expense',
                    amount=rounding_difference,
                    payment_method=decision.payment_method or links.get('payment_method') or 'other',
                    reference_no=f'{source}:rounding',
                    counterparty_name=links.get('counterparty_name') or 'Employees',
                    notes=f'Payroll rounding expense: exact {source_amount:.2f}; actual paid {actual_amount:.2f}; difference +{rounding_difference:.2f}.',
                    linked_record_type=row.source_entity_type,
                    linked_record_id=int(row.source_entity_id) if str(row.source_entity_id or '').isdigit() else None,
                    status='posted',
                ),
                username=username,
                commit=False,
            )
            rounding_tx_id = rounding_tx['id']

        row.validation_json = json.dumps({
            **validation,
            'payroll_payment_reconciliation': {
                'exact_net_pay': source_amount,
                'actual_amount_paid': actual_amount,
                'rounding_difference': rounding_difference,
                'payable_id': payable.id,
                'rounding_transaction_id': rounding_tx_id,
            },
        })
    elif effect in CASH_EFFECTS:
        account_id = decision.account_id or row.proposed_account_id
        account = _cash_posting_account(db, account_id, row.currency)
        source_amount = round(float(row.amount or 0), 2)
        actual_amount = round(float(decision.actual_amount_paid), 2) if decision.actual_amount_paid is not None else source_amount
        rounding_difference = round(actual_amount - source_amount, 2)
        base_notes = decision.notes or f'Accepted from {source}'
        if decision.actual_amount_paid is not None:
            direction_label = 'up' if rounding_difference > 0 else ('down' if rounding_difference < 0 else 'exactly')
            base_notes = (
                f'{base_notes} | Payroll exact net pay: {source_amount:.2f}; '
                f'actual amount paid: {actual_amount:.2f}; rounding difference: {rounding_difference:+.2f} ({direction_label}).'
            )
        tx = create_money_transaction(
            db,
            MoneyTransactionCreate(
                transaction_date=transaction_date,
                direction='in' if effect in {'cash_in', 'settlement'} else 'out',
                financial_account_id=account.id,
                module=row.source_app,
                category=decision.category or links.get('category') or 'Connected App',
                subcategory=links.get('subcategory'),
                level3_item=links.get('level3_item'),
                amount=actual_amount,
                payment_method=decision.payment_method or links.get('payment_method') or 'other',
                reference_no=source,
                counterparty_name=links.get('counterparty_name'),
                notes=base_notes,
                linked_record_type=row.source_entity_type,
                linked_record_id=int(row.source_entity_id) if str(row.source_entity_id or '').isdigit() else None,
                status='posted',
            ),
            username=username,
            commit=False,
        )
        row.accepted_transaction_id = tx['id']
        if row.source_app == 'pos' and (links.get('category') in {'POS Settlement', 'POS Refund'}):
            mapping_record = SimpleNamespace(
                module_slug='pos',
                category=links.get('category'),
                bucket=None,
                item=None,
                direction='in' if effect in {'cash_in', 'settlement'} else 'out',
                payment_method=None,
            )
            debit_account, credit_account = resolve_record_accounts(db, mapping_record, None, None)
            if not debit_account or not credit_account:
                raise ValueError(
                    f"Accounting posting rule required for module pos, category {links.get('category')}, "
                    f"direction {mapping_record.direction}."
                )
            entry = JournalEntry(
                entry_date=transaction_date,
                reference_no=f"POS-CASH-{row.id}",
                description=decision.notes or f"Accepted {links.get('category')} from {source}",
                source_module='pos',
                status='posted',
                posted_by=username,
            )
            db.add(entry)
            db.flush()
            db.add(JournalLine(
                journal_entry_id=entry.id,
                account_code=debit_account[0],
                account_name=debit_account[1],
                debit=actual_amount,
                credit=0,
                memo=links.get('category'),
            ))
            db.add(JournalLine(
                journal_entry_id=entry.id,
                account_code=credit_account[0],
                account_name=credit_account[1],
                debit=0,
                credit=actual_amount,
                memo=links.get('category'),
            ))
            row.accepted_journal_entry_id = entry.id
        if decision.actual_amount_paid is not None:
            row.validation_json = json.dumps({
                **validation,
                'payroll_payment_reconciliation': {
                    'exact_net_pay': source_amount,
                    'actual_amount_paid': actual_amount,
                    'rounding_difference': rounding_difference,
                },
            })
    elif effect == 'journal_only':
        journal = _loads(row.proposed_journal_json)
        lines = _journal_lines(journal)
        pending_lines = [JournalLine(
            account_code=str(line.get('account_code') or line.get('code') or '').strip(),
            account_name=str(line.get('account_name') or line.get('name') or '').strip(),
            debit=money(line.get('debit')),
            credit=money(line.get('credit')),
            memo=line.get('memo'),
        ) for line in lines]
        # Apply manual-ledger rules at acceptance as well as intake: source
        # proposals may predate account deactivation or a validator correction.
        # This must run before creating any posted entry or linked target.
        debit_total, credit_total = validate_journal(db, transaction_date, pending_lines)
        entry = JournalEntry(
            entry_date=transaction_date,
            reference_no=source,
            description=decision.notes or journal.get('description') or f'Accepted from {source}',
            source_module=row.source_app,
            status='posted',
            posted_by=username,
        )
        db.add(entry)
        db.flush()
        for line in pending_lines:
            line.journal_entry_id = entry.id
            db.add(line)
        record_audit(
            db,
            entity_type='journal_entry',
            entity_id=entry.id,
            action='posted_from_integration_review',
            user=_actor(username),
            after={'reference_no': source, 'debit_total': str(debit_total), 'credit_total': str(credit_total)},
            source_app=row.source_app,
            correlation_id=row.correlation_id,
        )
        row.accepted_journal_entry_id = entry.id
    elif effect == 'receivable':
        payload = _loads(row.payload_json)
        is_pos_room_charge = row.source_app == 'pos' and row.source_entity_type == 'room_charge'
        gross_amount = (_positive_pos_room_charge_amount(payload, row.amount)
                        if is_pos_room_charge else float(row.amount or 0))
        source_type = str(payload.get('source_type') or row.source_entity_type)
        source_id = payload.get('source_id') if is_pos_room_charge else row.source_entity_id
        rec_result = create_receivable(
            db,
            ReceivableCreate(
                source_type=source_type,
                source_id=int(source_id) if str(source_id or '').isdigit() else None,
                counterparty_name=links['counterparty_name'],
                receivable_type=links.get('receivable_type') or 'connected_app',
                transaction_date=transaction_date,
                due_date=links.get('due_date'),
                gross_amount=gross_amount,
                amount_collected=0,
                status='open',
                notes=decision.notes or source,
                external_source=str(payload.get('external_source') or row.source_app) if is_pos_room_charge else None,
                external_id=str(payload.get('external_id') or row.source_event_id) if is_pos_room_charge else None,
                reverses_source_type=links.get('reverses_source_type'),
                reverses_source_id=int(links['reverses_source_id']) if str(links.get('reverses_source_id') or '').isdigit() else None,
            ),
            commit=False,
        )
        row.accepted_receivable_id = int(rec_result['id'])
    elif effect == 'payable':
        pay = Payable(
            source_type=row.source_entity_type,
            source_id=int(row.source_entity_id) if str(row.source_entity_id or '').isdigit() else None,
            supplier_name=links['supplier_name'],
            payable_type=links.get('payable_type') or 'connected_app',
            bill_date=transaction_date,
            due_date=links.get('due_date'),
            gross_amount=row.amount,
            amount_paid=0,
            balance_due=row.amount,
            status='open',
            notes=decision.notes or source,
        )
        db.add(pay)
        db.flush()
        row.accepted_payable_id = pay.id
    elif effect == 'payable_adjustment':
        payable_adjustment_result = apply_purchase_return_adjustment(
            db,
            row,
            links,
            transaction_date,
            notes=decision.notes,
        )
        row.validation_json = json.dumps({
            **validation,
            'result': 'payable_adjusted',
            'payable_adjustment': payable_adjustment_result,
            'actual_amount_paid': float(decision.actual_amount_paid) if decision.actual_amount_paid is not None else None,
            'source_amount': float(row.amount or 0),
            'rounding_difference': round(float(decision.actual_amount_paid) - float(row.amount or 0), 2) if decision.actual_amount_paid is not None else None,
        })
    else:
        row.validation_json = json.dumps({
            **validation,
            'result': 'reference_linked',
            'target_type': links.get('target_type'),
            'target_id': links.get('target_id'),
        })

    row.status = 'accepted'
    row.reviewed_by = username
    row.reviewed_at = _now_iso()
    row.rejection_reason = None
    db.add(row)
    db.flush()
    record_audit(
        db,
        entity_type='integration_review_item',
        entity_id=row.id,
        action='accepted',
        user=reviewer if close else _actor(username),
        after={
            **({'register_close': {**close, 'reviewed_at': row.reviewed_at}} if close else {}),
            'status': row.status,
            'accepted_transaction_id': row.accepted_transaction_id,
            'accepted_journal_entry_id': row.accepted_journal_entry_id,
            'accepted_receivable_id': row.accepted_receivable_id,
            'accepted_payable_id': row.accepted_payable_id,
            'payable_adjustment': payable_adjustment_result,
        },
        source_app=row.source_app,
        correlation_id=row.correlation_id,
    )
    db.commit()
    db.refresh(row)
    return _serialize(row)


def reject_item(db: Session, item_id: int, reason: str | None, username: str | None):
    row = _locked_item(db, item_id)
    if is_delivery_row(row):
        raise ValueError('Expected delivery evidence must remain in reconciliation review; resolve payment evidence instead.')
    if row.status == 'accepted':
        raise ValueError('Accepted items cannot be rejected; reverse the accepted accounting record instead.')
    before = {'status': row.status}
    row.status = 'rejected'
    row.rejection_reason = reason or 'Rejected by reviewer'
    row.reviewed_by = username
    row.reviewed_at = _now_iso()
    db.add(row)
    db.flush()
    record_audit(
        db,
        entity_type='integration_review_item',
        entity_id=row.id,
        action='rejected',
        user=_actor(username),
        before=before,
        after={'status': row.status, 'reason': row.rejection_reason},
        source_app=row.source_app,
        correlation_id=row.correlation_id,
    )
    db.commit()
    db.refresh(row)
    return _serialize(row)


def retry_item(db: Session, item_id: int, username: str | None):
    row = _locked_item(db, item_id)
    if row.source_entity_type == MANUAL_POSTING_KIND:
        raise ValueError('Manual posting assertions are immutable documentary evidence.')
    if is_delivery_row(row):
        raise ValueError('Expected delivery evidence is immutable; refresh reconciliation review rather than retry processing.')
    if row.status not in {'validation_failed', 'rejected'}:
        raise ValueError('Only failed or rejected items can be retried.')
    validation = _current_validation(db, row)
    row.validation_json = json.dumps(validation)
    row.status = 'ready_for_review' if validation['valid'] else 'validation_failed'
    row.reviewed_by = username
    row.reviewed_at = _now_iso()
    row.rejection_reason = None
    db.add(row)
    db.flush()
    record_audit(
        db,
        entity_type='integration_review_item',
        entity_id=row.id,
        action='revalidated',
        user=_actor(username),
        after={'status': row.status, 'validation': validation},
        source_app=row.source_app,
        correlation_id=row.correlation_id,
    )
    db.commit()
    db.refresh(row)
    return _serialize(row)
