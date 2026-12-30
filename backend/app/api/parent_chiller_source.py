"""Private POS -> Accounting -> Operations Chiller aggregate transport."""
import hmac
import http.client
import json
import os
import re
import time
from hashlib import sha256

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.settings import looks_like_placeholder_secret, settings
from app.db.database import get_db
from app.services import chiller_ledger_evidence as evidence

PROPERTY = '253718'
POS_HOST = '127.0.0.1'
POS_PORT = 8100
POS_PATH = '/api/integrations/accounting/chiller-settlement-candidates'
POS_KEY = 'POS_CHILLER_MANIFEST_KEY'
OPERATIONS_KEY = 'ACCOUNTING_PARENT_CHILLER_KEY'
router = APIRouter()


def unavailable(status):
    return JSONResponse({'detail': 'Chiller source unavailable'}, status_code=status,
                        headers={'Cache-Control': 'private, no-store'})


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('Duplicate source field')
    return obj


def _secret(name):
    key = os.getenv(name, '').strip()
    others = {str(getattr(settings, attr, '') or '').strip() for attr in (
        'secret_key', 'integration_password', 'integration_secret', 'integration_api_key',
        'operations_integration_key', 'accounting_staff_purchase_key',
    )}
    others.update(v.strip() for attr, v in os.environ.items()
                  if attr != name and attr.endswith(('_KEY', '_SECRET', '_TOKEN', '_PASSWORD')))
    if (not re.fullmatch(r'[!-~]{32,256}', key) or len(set(key)) < 12
            or looks_like_placeholder_secret(key) or key in others):
        raise ValueError('Unavailable source credential')
    return key


def configuration():
    if os.getenv('ACCOUNTING_CHILLER_PROPERTY_ID') != PROPERTY:
        raise ValueError('Wrong property')
    revision = os.getenv('ACCOUNTING_CHILLER_MAPPING_REVISION', '')
    pin = os.getenv('ACCOUNTING_CHILLER_MAPPING_SHA256', '')
    raw = os.getenv('ACCOUNTING_CHILLER_ACCOUNT_SCOPE_JSON', '')
    scope_hash = os.getenv('ACCOUNTING_CHILLER_ACCOUNT_SCOPE_SHA256', '')
    if (not re.fullmatch(r'[a-zA-Z0-9._-]{1,64}', revision)
            or not re.fullmatch(r'[0-9a-f]{64}', pin)
            or len(raw) > 4096 or sha256(raw.encode()).hexdigest() != scope_hash):
        raise ValueError('Invalid source configuration')
    parsed = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(parsed, dict) or parsed.keys() != {'cash', 'gcash'}:
        raise ValueError('Invalid account scope')
    scope = {}
    for method, accounts in parsed.items():
        if not isinstance(accounts, dict) or not 0 < len(accounts) <= 20:
            raise ValueError('Invalid account scope')
        scope[method] = {}
        for ident, code in accounts.items():
            if not re.fullmatch(r'[1-9][0-9]{0,18}', ident) or not isinstance(code, str) or not code or len(code) > 80:
                raise ValueError('Invalid account scope')
            scope[method][int(ident)] = code
    scope_revision = sha256(json.dumps({
        'property_id': PROPERTY, 'mapping_revision': revision,
        'mapping_sha256': pin, 'account_scope_sha256': scope_hash,
    }, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return revision, pin, scope, scope_revision


def _fetch_candidates(key):
    deadline = time.monotonic() + 2
    # A direct stdlib connection never uses environment proxies or follows redirects.
    connection = http.client.HTTPConnection(POS_HOST, POS_PORT, timeout=2)
    try:
        connection.request('GET', POS_PATH, headers={'X-POS-Chiller-Manifest-Key': key,
                                                     'Accept-Encoding': 'identity', 'Connection': 'close'})
        with connection.getresponse() as response:
            if (response.status != 200
                    or response.getheader('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json'
                    or 'no-store' not in response.getheader('Cache-Control', '').lower()
                    or response.getheader('Content-Encoding', 'identity').lower() != 'identity'):
                raise ValueError('Wrong source response')
            body = bytearray()
            while chunk := response.read1(8192):
                body.extend(chunk)
                if len(body) > 2_097_152 or time.monotonic() > deadline:
                    raise ValueError('Source response exceeded limits')
            wrapper = json.loads(body, object_pairs_hook=_unique)
    finally:
        connection.close()
    if not isinstance(wrapper, dict) or wrapper.keys() != {'property_id', 'candidates'} or wrapper['property_id'] != PROPERTY:
        raise ValueError('Wrong source property')
    return wrapper['candidates']


@router.get('/parent-chiller-receipts', include_in_schema=False)
def parent_chiller(request: Request, db: Session = Depends(get_db)):
    if (request.client is None or request.client.host not in {'127.0.0.1', '::1'}
            or any(request.headers.get(h, '').strip() for h in ('x-forwarded-for', 'forwarded', 'x-real-ip'))
            or request.url.query):
        return unavailable(404)
    if os.getenv('ACCOUNTING_PARENT_CHILLER_SOURCE_ENABLED') != 'true':
        return unavailable(404)
    try:
        expected = _secret(OPERATIONS_KEY)
        supplied = request.headers.getlist('x-parent-chiller-key')
        if len(supplied) != 1 or not supplied[0].isascii() or not hmac.compare_digest(supplied[0], expected):
            return unavailable(401)
        reader_key = _secret(POS_KEY)
        revision, pin, scope, scope_revision = configuration()
        now = evidence._moment()
        day = now.astimezone(evidence.ZONE).date()
        candidate = _fetch_candidates(reader_key)
        result = evidence.verify_candidates(db, candidate, day=day, mapping_revision=revision,
                                            mapping_sha256=pin, account_scope=scope)
        if (not result or evidence._moment().astimezone(evidence.ZONE).date() != day
                or result['coverage'] != 'matched_chiller_ledger_receipts'
                or result['mapping_revision'] != revision or result['mapping_sha256'] != pin
                or result['sale_day'] != day.isoformat()):
            return unavailable(503)
        # Only the receipt-matched aggregate crosses this second hop. No
        # account ID/code, receipt reference, guest, refund or review ID.
        return JSONResponse({
            'property_id': PROPERTY, 'business_date': day.isoformat(),
            'coverage': result['coverage'], 'currency': 'PHP',
            'observed_at': result['observed_at'], 'scope_revision': scope_revision,
            'tenders': result['tenders'],
        }, headers={'Cache-Control': 'private, no-store'})
    except (http.client.HTTPException, OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError,
            UnicodeError, RecursionError, SQLAlchemyError):
        return unavailable(503)
