from __future__ import annotations

import json
import math
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.settings import settings
from app.db.database import get_db
from app.models.entities import User
from app.schemas.integration_review import IntegrationReviewCreate
from app.services.integration_review_service import create_review_item
from app.services import pos_manual_room_posting_assertion, pos_register_receipt

router = APIRouter()


def require_pos_integration_user(user: User = Depends(get_current_user)) -> User:
    if user.username != settings.integration_username:
        raise HTTPException(status_code=403, detail='POS compatibility intake requires the integration account')
    return user


def _amount(payload: dict[str, Any], *keys: str) -> float:
    for key in keys:
        value = payload.get(key)
        try:
            amount = round(float(value or 0), 2)
        except (TypeError, ValueError):
            continue
        if amount != 0:
            return abs(amount)
    return 0.0


def _event_id(kind: str, payload: dict[str, Any]) -> str:
    candidates = (
        payload.get('external_id'),
        payload.get('reference_no'),
        payload.get('order_no'),
        payload.get('posting_uuid'),
        payload.get('source_id'),
        payload.get('shift_name'),
    )
    identity = next((str(value) for value in candidates if value not in (None, '')), None)
    if not identity:
        identity = json.dumps(payload, sort_keys=True, default=str, separators=(',', ':'))
    return f'pos:{kind}:{identity}'


def _create_review(
    db: Session,
    *,
    kind: str,
    payload: dict[str, Any],
    effect: str,
    amount: float = 0,
    account_id: int | None = None,
    links: dict[str, Any] | None = None,
    register_sender=None,
    close_key=None,
):
    source_event_id = _event_id(kind, payload)
    source_id = payload.get('linked_record_id') or payload.get('source_id') or payload.get('external_id') or payload.get('order_no')
    review = IntegrationReviewCreate(
        source_app='pos',
        source_event_id=source_event_id,
        source_entity_type=kind,
        source_entity_id=str(source_id) if source_id not in (None, '') else None,
        source_revision=1,
        financial_effect=effect,
        amount=amount,
        currency=str(payload.get('currency') or 'PHP').upper(),
        proposed_account_id=account_id,
        proposed_links=links or {},
        payload=payload,
        correlation_id=str(payload.get('order_no') or payload.get('reference_no') or source_event_id),
        idempotency_key=close_key or source_event_id,
    )
    try:
        if register_sender is not None:
            result = create_review_item(db, review, register_sender=register_sender)
            receipt = pos_register_receipt.receipt(db, result)
            if close_key and receipt.get('version') != 2:
                raise ValueError('Original POS close binding unavailable. Review the intake evidence.')
            return {**result, 'register_close_receipt': receipt}
        return create_review_item(db, review)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post('/cashflow')
def cashflow(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    _user: User = Depends(require_pos_integration_user),
):
    direction = str(payload.get('direction') or '').lower()
    if direction not in {'in', 'out'}:
        raise HTTPException(status_code=422, detail='POS cashflow direction must be in or out')
    return _create_review(
        db,
        kind='cashflow_transaction',
        payload=payload,
        effect='cash_in' if direction == 'in' else 'cash_out',
        amount=_amount(payload, 'amount'),
        account_id=payload.get('financial_account_id'),
        links={
            'category': payload.get('category') or 'POS',
            'subcategory': payload.get('subcategory'),
            'payment_method': payload.get('payment_method'),
            'counterparty_name': payload.get('counterparty_name'),
            'transaction_date': payload.get('transaction_date'),
            'reference_no': payload.get('reference_no'),
        },
    )


@router.post('/transfer')
def transfer(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    _user: User = Depends(require_pos_integration_user),
):
    reference = payload.get('reference_no') or _event_id('cash_transfer', payload)
    return _create_review(
        db,
        kind='cash_transfer',
        payload=payload,
        effect='reference_only',
        amount=_amount(payload, 'amount'),
        links={
            'target_type': 'pos_cash_transfer',
            'target_id': str(reference),
            'from_account_id': payload.get('from_account_id'),
            'to_account_id': payload.get('to_account_id'),
            'transaction_date': payload.get('transfer_date'),
            'reference_no': payload.get('reference_no'),
        },
    )


@router.post('/room-charge')
def room_charge(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    _user: User = Depends(require_pos_integration_user),
):
    if payload.get('event_type') == pos_manual_room_posting_assertion.EVENT:
        return pos_manual_room_posting_assertion.ingest(db, payload)
    try:
        gross = float(payload.get('gross_amount') or 0)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(status_code=422, detail='A finite room-charge amount is required.') from None
    if not math.isfinite(gross) or gross == 0:
        raise HTTPException(status_code=422, detail='A finite nonzero room-charge amount is required.')
    declared_type = str(payload.get('source_type') or '').strip()
    if gross < 0 and declared_type not in {'', 'pos_room_charge_reversal'}:
        raise HTTPException(status_code=422, detail='Negative room charges must be typed as reversals.')
    if gross > 0 and declared_type == 'pos_room_charge_reversal':
        raise HTTPException(status_code=422, detail='A reversal may not create a positive room receivable.')
    # Retain negative reversal events for documentary review; do not create
    # a new positive guest receivable or book an unverified adjustment.
    effect = 'reference_only' if gross < 0 else 'receivable'
    links = {
        'counterparty_name': payload.get('counterparty_name'),
        'receivable_type': payload.get('receivable_type') or 'guest_balance',
        'transaction_date': payload.get('transaction_date'),
        'source_type': payload.get('source_type'),
        'source_id': payload.get('source_id'),
        'reverses_source_type': payload.get('reverses_source_type'),
        'reverses_source_id': payload.get('reverses_source_id'),
    }
    if effect == 'reference_only':
        links.update({
            'target_type': 'pos_room_charge_reversal',
            'target_id': str(payload.get('source_id') or _event_id('room_charge', payload)),
            'reversal_review_only': True,
            'requires_original_charge_evidence': True,
        })
    return _create_review(
        db,
        kind='room_charge',
        payload=payload,
        effect=effect,
        amount=abs(round(gross, 2)),
        links=links,
    )


@router.post('/order')
def order(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    _user: User = Depends(require_pos_integration_user),
):
    reservation_id=payload.get('breakfast_reservation_id')
    if reservation_id:
        from app.models.entities import BreakfastReservation
        from app.services.breakfast_entitlement import order_identity
        row=db.get(BreakfastReservation,str(reservation_id))
        if (not row or payload.get('order_uuid')!=order_identity(str(reservation_id))
            or (row.pos_order_uuid and row.pos_order_uuid!=payload.get('order_uuid'))):
            raise HTTPException(409,'Breakfast order must match its original reserved guest slots.')
    total = sum(
        float(line.get('quantity') or 0) * float(line.get('unit_price') or 0) - float(line.get('discount_amount') or 0)
        for line in payload.get('lines') or []
    )
    order_no = str(payload.get('order_no') or payload.get('external_id') or _event_id('order_finalized', payload))
    return _create_review(
        db,
        kind='order_finalized',
        payload=payload,
        effect='reference_only',
        amount=round(max(total, 0), 2),
        links={
            'target_type': 'pos_order',
            'target_id': order_no,
            'order_no': payload.get('order_no'),
            'transaction_date': payload.get('order_date'),
            'payment_method': payload.get('payment_method'),
            'counterparty_name': payload.get('counterparty'),
            'inventory_owner': 'inventory',
            'note': 'Revenue context only; Inventory owns stock consumption and COGS.',
        },
    )


@router.post('/order-void')
def order_void(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    _user: User = Depends(require_pos_integration_user),
):
    order_no = str(payload.get('order_no') or _event_id('order_voided', payload))
    return _create_review(
        db,
        kind='order_voided',
        payload=payload,
        effect='reference_only',
        links={
            'target_type': 'pos_order_void',
            'target_id': order_no,
            'order_no': payload.get('order_no'),
            'reason': payload.get('reason'),
        },
    )


@router.post('/reconciliation')
def reconciliation(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    _user: User = Depends(require_pos_integration_user),
):
    if 'close_identity' in payload:
        raise HTTPException(400, 'Use versioned register close intake.')
    return _reconciliation(db, _user, payload)


@router.post('/reconciliation/v2')
def reconciliation_v2(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    _user: User = Depends(require_pos_integration_user),
):
    try:
        key = pos_register_receipt.strict_key(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _reconciliation(db, _user, payload, key)


def _reconciliation(db, _user, payload, key=None):
    try:
        proof = pos_register_receipt.document(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    target_id = f"{payload.get('reconciliation_date') or ''}:{payload.get('shift_name') or ''}"
    return _create_review(
        db,
        kind='register_reconciliation',
        register_sender=_user,
        close_key=key,
        payload=payload,
        effect='reference_only',
        amount=proof['cents'] / 100,
        account_id=payload.get('financial_account_id'),
        links={
            'target_type': 'pos_register_reconciliation',
            'target_id': target_id,
            'transaction_date': payload.get('reconciliation_date'),
            'shift_name': payload.get('shift_name'),
            'actual_counted': payload.get('actual_counted'),
            'status': payload.get('status'),
        },
    )
