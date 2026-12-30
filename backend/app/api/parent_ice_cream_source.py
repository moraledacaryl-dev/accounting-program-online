"""Direct private aggregate of independently reviewed Ice Cream manual cash receipts."""
import hmac
import os
import re
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.business_clock import business_today
from app.core.settings import looks_like_placeholder_secret, settings
from app.db.database import get_db
from app.services import ice_cream_manual_evidence as evidence

PROPERTY = '253718'
KEY_NAME = 'ACCOUNTING_PARENT_ICE_CREAM_KEY'
COVERAGE = 'reviewed_ice_cream_manual_cash_receipts'
router = APIRouter()


def unavailable(status):
    return JSONResponse({'detail': 'Ice Cream receipt source unavailable'}, status_code=status,
                        headers={'Cache-Control': 'private, no-store'})


def source_key():
    key = os.getenv(KEY_NAME, '').strip()
    others = {str(getattr(settings, name, '') or '').strip() for name in (
        'secret_key', 'integration_password', 'integration_secret', 'integration_api_key',
        'operations_integration_key', 'accounting_staff_purchase_key',
    )}
    # Source-specific credentials must remain separate from POS, Chiller,
    # Pool, Reception, room and any other current/future local integration.
    others.update(value.strip() for name, value in os.environ.items()
                  if name != KEY_NAME and name.endswith(('_KEY', '_SECRET', '_TOKEN', '_PASSWORD')))
    if (not re.fullmatch(r'[!-~]{32,256}', key) or len(set(key)) < 12
            or looks_like_placeholder_secret(key) or key in others):
        raise ValueError('Unavailable source credential')
    return key


def _aggregate(result, scope, prior, day, now):
    fields = {'coverage', 'source', 'business_date', 'observed_at', 'scope_sha256',
              'receipt_set_sha256', 'receipt_count', 'recorded_cash_centavos', 'complete'}
    if (not isinstance(result, dict) or result.keys() != fields or result['coverage'] != COVERAGE
            or result['source'] != 'daily_cash_staff' or result['complete'] is not False
            or result['scope_sha256'] != scope or result['business_date'] != day.isoformat()
            or not re.fullmatch(r'[0-9a-f]{64}', result['receipt_set_sha256'])
            or (prior is not None and result['receipt_set_sha256'] != prior)
            or type(result['receipt_count']) is not int or not 0 < result['receipt_count'] <= 1000
            or type(result['recorded_cash_centavos']) is not int
            or not result['receipt_count'] <= result['recorded_cash_centavos'] <= 10_000_000_000):
        return None
    observed = evidence._instant(result['observed_at'])
    if business_today(observed) != day.isoformat() or not timedelta(0) <= now - observed <= timedelta(minutes=2):
        return None
    # Only the source/scope/receipt-set identities and aggregate count/cents
    # travel. No individual reference, amount, transaction, staff or reviewer.
    return {**result, 'property_id': PROPERTY, 'currency': 'PHP'}


@router.get('/parent-ice-cream-receipts', include_in_schema=False)
def parent_ice_cream(request: Request, db: Session = Depends(get_db)):
    if (request.client is None or request.client.host not in {'127.0.0.1', '::1'}
            or any(request.headers.get(h, '').strip() for h in ('x-forwarded-for', 'forwarded', 'x-real-ip'))
            or request.url.query):
        return unavailable(404)
    if os.getenv('ACCOUNTING_PARENT_ICE_CREAM_SOURCE_ENABLED') != 'true':
        return unavailable(404)
    scope = os.getenv('ACCOUNTING_PARENT_ICE_CREAM_SCOPE_SHA256', '')
    # Optional independently captured same-snapshot proof. Ordinary current-day
    # reads are dynamic, retaining the exact newly observed receipt-set hash
    # instead of expecting an earlier set to contain later approved receipts.
    prior = os.getenv('ACCOUNTING_PARENT_ICE_CREAM_RECEIPT_SET_SHA256', '') or None
    if (os.getenv('ACCOUNTING_PARENT_ICE_CREAM_PROPERTY_ID') != PROPERTY
            or not re.fullmatch(r'[0-9a-f]{64}', scope)
            or prior is not None and not re.fullmatch(r'[0-9a-f]{64}', prior)):
        return unavailable(503)
    try:
        expected = source_key()
        supplied = request.headers.getlist('x-parent-ice-cream-key')
        if len(supplied) != 1 or not supplied[0].isascii() or not hmac.compare_digest(supplied[0], expected):
            return unavailable(401)
        day = date.fromisoformat(business_today(evidence._moment()))
        result = evidence.read_approved_receipts(db, day=day, expected_scope_sha256=scope,
                                                 expected_receipt_set_sha256=prior)
        now = evidence._moment()
        if business_today(now) != day.isoformat():
            return unavailable(503)
        body = _aggregate(result, scope, prior, day, now)
        if body is None:
            return unavailable(503)
        return JSONResponse(body, headers={'Cache-Control': 'private, no-store'})
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError, SQLAlchemyError):
        return unavailable(503)
