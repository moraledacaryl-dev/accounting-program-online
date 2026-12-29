"""A read-only price comparison attached to the original online observation."""
import json
import os

from fastapi import HTTPException
from sqlalchemy import select

from app.core.business_clock import business_today
from app.models.entities import AuditEvent, SystemSetting, User
from app.services import daily_cash_lane as cash, pool_tariff as tariff
from app.services.audit_service import record_audit

ENTITY = 'online_pool_tariff'
HOLD = 'Original Pool rate evidence unavailable or changed. Flag for review.'


def enabled():
    return tariff.enabled() and os.getenv('ACCOUNTING_ONLINE_POOL_TARIFF_ENABLED') == 'true'


def current(db, *, lock=False):
    # Read only the canonical Pool Money price, never a wallet balance or a cash grant.
    account = cash.account(db, cash.config(), 'pool_money', lock=lock)
    day = business_today()
    return account.id, day, tariff.schedule(db, account.id, day)['current']


def capture(db, payload):
    price = None
    if (enabled() and payload.payment_purpose == 'pool'
            and payload.pool_service_date == payload.payment_date
            and payload.payment_date.isoformat() == business_today()):
        try:
            account_id, day, price = current(db, lock=True)
        except HTTPException:
            raise HTTPException(503, 'Pool rates unavailable. Ask the owner to check the account and rates.') from None
        if day != payload.payment_date.isoformat():
            raise HTTPException(409, 'Business date changed. Reopen payment evidence.')
    if payload.tariff_revision != (price and price['revision']) or (payload.tariff_exception and not price):
        raise HTTPException(409, 'Pool rates changed. Reopen payment evidence.')
    if price:
        if payload.tariff_exception and not (payload.note or '').strip():
            raise HTTPException(422, 'Explain the difference in Notes.')
        snap = tariff.quote(price, payload.pool_adults, payload.pool_children, payload.amount, payload.tariff_exception)
        return dict(pool_account=account_id, snapshot=snap)


def fingerprint(base, evidence, actor, staff, request_key):
    from app.services.pool_online_purpose import digest
    return digest([base, evidence, actor, staff, request_key]) if evidence else base


def attach(db, row, evidence):
    db.flush()
    record_audit(db, entity_type=ENTITY, entity_id=row.id, action='reported',
                 user=db.get(User, row.actor_id), after=evidence)


def read(db, row):
    """Check the immutable report, including both original references and the precise wallet."""
    from app.services import pool_online_purpose as pool, reception_payment_observation as service
    base = service._key(dict(
        payment_date=row.business_date.isoformat(), method=row.method, amount=format(row.amount, '.2f'),
        online_reference=row.online_reference, receipt=row.issuer_receipt_no, missing_reason=row.missing_reference_reason,
        booking_reference=row.booking_reference, folio_reference=row.folio_reference, note=row.note, photo_sha=row.photo_sha256,
        reported_destination=dict(key=row.reported_destination_key, label=row.reported_destination_label,
                                  id=row.reported_destination_account_id, code=row.reported_destination_account_code),
        purpose=json.loads(pool.canonical(pool.report_snapshot(row)))))
    if row.payload_hash == base:
        return None  # Legacy or out-of-date service day. Never look up today's price for it.
    events = db.scalars(select(AuditEvent).filter_by(entity_type=ENTITY, entity_id=row.id,
                                                     user_id=row.actor_id, action='reported').limit(2)).all()
    try:
        if len(events) != 1:
            raise ValueError()
        evidence = json.loads(events[0].after_json)
        if fingerprint(base, evidence, row.actor_id, row.canonical_staff_id, row.request_key) != row.payload_hash:
            raise ValueError()
        snap = evidence['snapshot']
        tariff.Snapshot.model_validate(snap)
        if row.pool_service_date != row.business_date or snap['effective_from'] > row.business_date.isoformat():
            raise ValueError()
        rate = {key: snap[key] for key in tariff.Price.model_fields}
        exception = None if snap['kind'] == 'standard' else snap['kind']
        if tariff.quote(rate, row.pool_adults, row.pool_children, row.amount, exception) != snap:
            raise ValueError()
        stored = db.get(SystemSetting, snap['revision'])
        if (not stored or not stored.key.startswith(tariff.prefix(evidence['pool_account']))
                or tariff.stored_rates(stored) != {k:snap[k] for k in tariff.Rates.model_fields}):
            raise ValueError()
        return evidence
    except (KeyError, TypeError, ValueError, HTTPException):
        raise HTTPException(409, HOLD) from None


def replay(db, row, payload, base):
    evidence = read(db, row) if row.payment_purpose == 'pool' else None
    snap = evidence['snapshot'] if evidence else {}
    kind = snap.get('kind')
    return (payload.tariff_revision == snap.get('revision')
            and payload.tariff_exception == (None if kind == 'standard' else kind)
            and fingerprint(base, evidence, row.actor_id, row.canonical_staff_id, row.request_key) == row.payload_hash)


def hold(evidence):
    if evidence and evidence['snapshot']['kind'] != 'standard':
        return ('Amount differs from the Pool rate. Flag the original receipt. Discounts, partial payments '
                'and refunds need separate allocation evidence.')
