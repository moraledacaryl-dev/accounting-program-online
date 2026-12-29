"""Append-only Pool Money prices. Never infer admissions or change the amount received."""
import json
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.business_clock import business_today
from app.models.entities import SystemSetting
from app.services.audit_service import record_audit


def enabled():
    return os.getenv('ACCOUNTING_POOL_TARIFF_ENABLED') == 'true'


class Rates(BaseModel):
    model_config = ConfigDict(extra='forbid')
    effective_from: date
    adult_centavos: int = Field(strict=True, gt=0, le=99999999)
    child_centavos: int = Field(strict=True, gt=0, le=99999999)

    @field_validator('effective_from', mode='before')
    @classmethod
    def calendar_date(cls, raw):
        if not isinstance(raw, str) or date.fromisoformat(raw).isoformat() != raw:
            raise ValueError('Choose a Manila calendar date.')
        return raw


class Change(Rates):
    previous_revision: int = Field(strict=True, ge=0)


class Price(Rates):
    revision: int = Field(strict=True, gt=0)


class Snapshot(Price):
    received_centavos: int = Field(strict=True, gt=0)
    expected_centavos: int = Field(strict=True, gt=0)
    kind: Literal['standard', 'discount', 'exception']


def prefix(account_id):
    return f'pool-tariff:{account_id}:'


def stored_rates(setting):
    try:
        return Rates.model_validate_json(setting.value_json).model_dump(mode='json')
    except ValueError:
        raise HTTPException(409, 'Original Pool rate evidence unavailable. Hold for review.') from None


def schedule(db, account_id, day, owner=False):
    rows = db.scalars(select(SystemSetting).where(
        SystemSetting.key.startswith(prefix(account_id))).order_by(SystemSetting.id)).all()
    by_date = {}
    latest = 0
    try:
        for row in rows:
            if row.key != prefix(account_id) + str(latest):
                raise ValueError()
            rates = stored_rates(row)
            latest = row.id
            by_date[rates['effective_from']] = dict(rates, revision=latest)
    except ValueError:
        raise HTTPException(503, 'Pool rates need owner review.') from None
    start = max((d for d in by_date if d <= day), default=None)
    result = {'current': by_date.get(start)}
    if owner:
        result.update(revision=latest, upcoming=[by_date[d] for d in sorted(by_date) if d > day])
    return result


def save(db, account_id, user, change):
    # The caller holds the canonical account lock. The unique key also fences
    # two submissions that read the same predecessor before either commits.
    key = prefix(account_id) + str(change.previous_revision)
    rates = change.model_dump(mode='json', exclude={'previous_revision'})
    existing = db.scalar(select(SystemSetting).where(SystemSetting.key == key))
    if existing:
        if existing.updated_by == user.username and stored_rates(existing) == rates:
            return {'revision': existing.id}
        raise HTTPException(409, 'Pool rates changed. Refresh before saving.')
    day = business_today()
    if rates['effective_from'] < day:
        raise HTTPException(422, 'Choose today or a later Manila date.')
    if schedule(db, account_id, day, True)['revision'] != change.previous_revision:
        raise HTTPException(409, 'Pool rates changed. Refresh before saving.')
    setting = SystemSetting(key=key, value_json=json.dumps(rates), updated_by=user.username)
    db.add(setting)
    try:
        db.flush()
        record_audit(db, entity_type='pool_tariff', entity_id=setting.id, action='scheduled', user=user,
                     after=dict(rates, account_id=account_id, previous_revision=change.previous_revision,
                                recorded_at=datetime.now(timezone.utc).isoformat()))
        result = {'revision': setting.id}
        db.commit()
        return result
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, 'Pool rates changed. Refresh before saving.') from None


def quote(price, adults, children, amount, exception):
    expected = price['adult_centavos'] * adults + price['child_centavos'] * children
    paid = amount * 100
    if paid == expected and exception is None:
        kind = 'standard'
    elif paid < expected and exception == 'discount':
        kind = 'discount'
    elif paid != expected and exception == 'exception':
        kind = 'exception'
    else:
        raise HTTPException(422, 'Check the amount and explain any difference. Record refunds separately.')
    return dict(price, expected_centavos=expected, received_centavos=int(paid), kind=kind)


def for_entry(db, account_id, payload, existing):
    if payload.category != 'pool_sales':
        if payload.tariff_revision is not None or payload.tariff_exception:
            raise HTTPException(422, 'Rates apply only to pool receipts.')
        return None
    # A lost response must replay the original evidence even after a rate change.
    if existing is not None:
        price = {k: existing[k] for k in Price.model_fields} if existing else None
    else:
        price = schedule(db, account_id, payload.business_date)['current'] if enabled() else None
    if payload.tariff_revision != (price and price['revision']) or (not price and payload.tariff_exception):
        raise HTTPException(409, 'Pool rates changed. Refresh and check the original receipt.')
    if price:
        return quote(price, payload.pool_adults, payload.pool_children, payload.amount, payload.tariff_exception)


def check_snapshot(row, meta):
    snap = Snapshot.model_validate(meta['pool_tariff'])
    price = {k: meta['pool_tariff'][k] for k in Price.model_fields}
    if (meta['category'] != 'pool_sales' or meta['account'] != 'pool_money'
            or snap.effective_from.isoformat() > row.transaction_date
            or any(type(meta[k]) is not int or not 0 <= meta[k] <= 1000 for k in ('pool_adults','pool_children'))
            or quote(price, meta['pool_adults'], meta['pool_children'], Decimal(str(row.amount)),
                     None if snap.kind == 'standard' else snap.kind) != meta['pool_tariff']):
        raise ValueError()


def verify_original(db, row, snapshot):
    stored = db.get(SystemSetting, snapshot['revision'])
    if (not stored or not stored.key.startswith(prefix(row.financial_account_id))
            or stored_rates(stored) != {k: snapshot[k] for k in Rates.model_fields}):
        raise HTTPException(409, 'Original Pool rate evidence unavailable. Hold for review.')
