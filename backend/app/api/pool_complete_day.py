"""Named owner register certification and independently protected direct source GET."""
import hmac,json,os
import re
from contextlib import contextmanager
from datetime import date
from zoneinfo import ZoneInfo
from fastapi import APIRouter,Depends,Header,Request,Response,HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError
from app.api.deps import get_current_user
from app.api.reception_private import require_private_reception_peer
from app.db.database import get_db
from app.models.pool_complete_day import PoolCompleteDayEvidence
from app.services import pool_complete_day as service, parent_pool_intraday as intraday

router=APIRouter()
private_router=APIRouter(dependencies=[Depends(require_private_reception_peer)])


def operator(response:Response,user=Depends(get_current_user),x_pool_register_operator:str|None=Header(default=None)):
    response.headers['Cache-Control']='private, no-store'
    if x_pool_register_operator!=str(user.id):service.cash.lane.fail(409,'Account changed. Reopen Pool register.')
    return user

@router.get('/owner/{business_date}')
def owner_day(business_date:date,db:Session=Depends(get_db),user=Depends(operator)):
    return service.owner_day(db,user,business_date)

@router.post('/owner/certify')
def certify(payload:service.RegisterProof,db:Session=Depends(get_db),user=Depends(operator)):
    return service.issue(db,user,payload)

@router.get('/owner/register/{certificate_id}')
def document(certificate_id:int,db:Session=Depends(get_db),user=Depends(get_current_user)):
    service.checked_policy()
    service.cash.lane.reviewer(service.cash.lane.config(),user)
    service.policy.reviewer_actor(db,service.payment.require_payment_scope(db),user.id)
    row=db.get(PoolCompleteDayEvidence,certificate_id)
    if not row or service.sha256(row.register_bytes).hexdigest()!=row.register_sha256:
        raise HTTPException(404,'Pool register unavailable.')
    suffix={'image/jpeg':'jpg','image/png':'png','application/pdf':'pdf'}[row.register_mime]
    return Response(row.register_bytes,media_type=row.register_mime,headers={
        'Cache-Control':'private, no-store','Content-Disposition':f'attachment; filename="pool-register-{certificate_id}.{suffix}"',
        'X-Content-Type-Options':'nosniff'})

def _unique_key_fields(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError('Unavailable source credential')
    return values


def _authorized_key(setting="ACCOUNTING_POOL_RECEIPTS_KEY", *, excluded_keys=()):
    from app.core.settings import settings,looks_like_placeholder_secret
    key=os.getenv(setting,'').strip()
    other={str(getattr(settings,k,'') or '').strip() for k in ('secret_key','integration_receive_secret','integration_secret','integration_api_key','integration_password','operations_integration_key','accounting_staff_purchase_key')}
    other.update(os.getenv(k,'').strip() for k in ('ACCOUNTING_RECEPTION_CASH_KEY','ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY',
       'ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY','ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN','ACCOUNTING_POS_BREAKFAST_KEY',
       'ACCOUNTING_POOL_REGISTER_KEY','RECEPTION_ACCOUNTING_POOL_RECEIPTS_KEY'))
    other.update(os.getenv(name, '').strip() for name in excluded_keys)
    # The aggregate credential must never authenticate a receipt-level source.
    other.update(os.getenv(name, '').strip() for name in (
        'ACCOUNTING_POOL_RECEIPTS_KEY', 'ACCOUNTING_PARENT_POOL_PAYMENTS_KEY',
        'ACCOUNTING_PARENT_ROOM_REGISTRY_KEY', 'ACCOUNTING_POOL_RECEIPT_EVIDENCE_KEY',
    ) if name != setting)
    # Same dedicated-key rule as the sibling Chiller and Ice Cream sources;
    # avoid silently accepting future local credentials not known by name.
    other.update(value.strip() for name, value in os.environ.items()
                 if name != setting and name.endswith(('_KEY', '_SECRET', '_TOKEN', '_PASSWORD')))
    raw_keys = os.getenv('INTEGRATION_API_KEYS_JSON', '') or '{}'
    if len(raw_keys) > 32768:
        raise ValueError('Unavailable source credential')
    mapped = json.loads(raw_keys, object_pairs_hook=_unique_key_fields)
    if not isinstance(mapped, dict) or any(not isinstance(value, str) for value in mapped.values()):
        raise ValueError('Unavailable source credential')
    other.update(value.strip() for value in mapped.values())
    if (not re.fullmatch(r'[!-~]{32,256}', key) or len(set(key)) < 12
            or looks_like_placeholder_secret(key) or key in other):
        raise ValueError('Unavailable source credential')
    return key

def _direct_pool_request(request: Request):
    # Private source contract is exact and query-free. Even blank/duplicate
    # forwarding headers are ambiguous, so never accept proxy/query variants.
    return not request.url.query and not any(
        name in request.headers for name in ('x-forwarded-for', 'forwarded', 'x-real-ip'))


def _matches_single_key(request: Request, header: str, expected: str):
    supplied = request.headers.getlist(header)
    return (len(supplied) == 1 and supplied[0].isascii()
            and hmac.compare_digest(expected, supplied[0]))


@contextmanager
def _read_only_proof(db):
    # Revalidate the register and all its proofs in one consistent snapshot.
    if db.get_bind().dialect.name == 'postgresql':
        if db.in_transaction():
            raise ValueError('Pool proof requires a fresh transaction')
        connection = db.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
        connection.exec_driver_sql('SET TRANSACTION READ ONLY')
    with db.no_autoflush:
        yield


@private_router.get('/pool-receipts/{business_date}',include_in_schema=False)
def source(business_date:date,request:Request,db:Session=Depends(get_db)):
    def unavailable(status):return JSONResponse({'detail':'Payments unavailable'},status_code=status,headers={'Cache-Control':'private, no-store'})
    if not _direct_pool_request(request) or os.getenv('ACCOUNTING_POOL_COMPLETE_EXPORT_ENABLED')!='true' or not service.enabled():return unavailable(404)
    try:
        key=_authorized_key()
        if not _matches_single_key(request,'x-pool-receipts-key',key):return unavailable(401)
        with _read_only_proof(db):
            payload=service.receipt_projection(db,business_date)
        body=JSONResponse(payload,headers={'Cache-Control':'private, no-store'})
        if len(body.body)>524288:return unavailable(503)
        return body
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,ArithmeticError,SQLAlchemyError,RecursionError):
        return unavailable(503)


PROPERTY = '253718'
MANILA = ZoneInfo('Asia/Manila')


def _parent_pool_unavailable(status):
    return JSONResponse(
        {'detail': 'Pool totals unavailable'}, status_code=status,
        headers={'Cache-Control': 'private, no-store'},
    )


@private_router.get('/parent-pool-payments', include_in_schema=False)
def parent_pool_payments(
    request: Request,
    db: Session = Depends(get_db),
):
    if not _direct_pool_request(request) or os.getenv('ACCOUNTING_PARENT_POOL_PAYMENTS_ENABLED') != 'true' or not service.enabled():
        return _parent_pool_unavailable(404)
    mapping = os.getenv('ACCOUNTING_PARENT_POOL_MAPPING_REVISION', '')
    if (os.getenv('ACCOUNTING_PARENT_POOL_PROPERTY_ID') != PROPERTY
            or not re.fullmatch(r'[0-9a-f]{64}', mapping)):
        return _parent_pool_unavailable(503)
    try:
        key = _authorized_key('ACCOUNTING_PARENT_POOL_PAYMENTS_KEY', excluded_keys=(
            'ACCOUNTING_POOL_RECEIPTS_KEY', 'ACCOUNTING_PARENT_ROOM_REGISTRY_KEY',
            'PARENT_RESORT_OVERVIEW_ROOM_REGISTRY_KEY', 'ACCOUNTING_POOL_RECEIPT_EVIDENCE_KEY',
        ))
        if not _matches_single_key(request,'x-parent-pool-payments-key',key):
            return _parent_pool_unavailable(401)
        day = service.now().astimezone(MANILA).date()
        enabled = os.getenv('ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED') == 'true'
        include_bank = os.getenv('ACCOUNTING_PARENT_POOL_BANK_ENABLED') == 'true'
        with _read_only_proof(db):
            # A broken or superseded close must never fall back to provisional figures.
            if enabled and service.latest(db, day) is None:
                totals = intraday.reports(db, day, mapping, include_bank=include_bank)
                coverage = 'reported_pool_receipts'
            else:
                source = service.verified(db, day)
                pin = service.configuration_revision(source['scope']) if enabled else source['mapping_revision']
                if source['business_date'] != day.isoformat() or pin != mapping:
                    return _parent_pool_unavailable(503)
                coverage = 'complete_pool_receipt_evidence'
                methods = ('cash', 'gcash', 'bank_transfer') if include_bank else ('cash', 'gcash')
                totals = {
                    ('bank' if method == 'bank_transfer' else method):
                    {field: source['totals'][method][field] for field in ('centavos', 'adults', 'children')}
                    for method in methods
                }
        observed = service.now()
        if observed.astimezone(MANILA).date() != day:
            return _parent_pool_unavailable(503)
        return JSONResponse({
            'property_id': PROPERTY,
            'business_date': day.isoformat(),
            'observed_at': observed.isoformat(),
            'coverage': coverage,
            'currency': 'PHP',
            **totals,
        }, headers={'Cache-Control': 'private, no-store'})
    except (HTTPException, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, SQLAlchemyError, RecursionError):
        return _parent_pool_unavailable(503)
