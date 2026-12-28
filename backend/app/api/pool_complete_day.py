"""Named owner register certification and independently protected direct source GET."""
import hmac,os
from datetime import date
from fastapi import APIRouter,Depends,Header,Response,HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError
from app.api.deps import get_current_user
from app.api.reception_private import require_private_reception_peer
from app.db.database import get_db
from app.models.pool_complete_day import PoolCompleteDayEvidence
from app.services import pool_complete_day as service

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

def _authorized_key():
    from app.core.settings import settings,looks_like_placeholder_secret
    key=os.getenv('ACCOUNTING_POOL_RECEIPTS_KEY','').strip()
    other={str(getattr(settings,k,'') or '').strip() for k in ('secret_key','integration_receive_secret','integration_secret','integration_api_key','integration_password','operations_integration_key','accounting_staff_purchase_key')}
    other.update(os.getenv(k,'').strip() for k in ('ACCOUNTING_RECEPTION_CASH_KEY','ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY',
       'ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY','ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN','ACCOUNTING_POS_BREAKFAST_KEY',
       'ACCOUNTING_POOL_REGISTER_KEY','RECEPTION_ACCOUNTING_POOL_RECEIPTS_KEY'))
    if not (32<=len(key)<=256 and key.isascii() and key.isprintable() and not looks_like_placeholder_secret(key) and key not in other):
        raise ValueError('Unavailable source credential')
    return key

@private_router.get('/pool-receipts/{business_date}',include_in_schema=False)
def source(business_date:date,db:Session=Depends(get_db),x_pool_receipts_key:str|None=Header(default=None)):
    def unavailable(status):return JSONResponse({'detail':'Payments unavailable'},status_code=status,headers={'Cache-Control':'private, no-store'})
    if os.getenv('ACCOUNTING_POOL_COMPLETE_EXPORT_ENABLED')!='true' or not service.enabled():return unavailable(404)
    try:
        key=_authorized_key()
        if not x_pool_receipts_key or not x_pool_receipts_key.isascii() or not hmac.compare_digest(key,x_pool_receipts_key):return unavailable(401)
        # Use one read-only, repeatable source snapshot for the entire proof
        # revalidation. The direct peer/key dependencies do not access DB.
        if db.get_bind().dialect.name=='postgresql':
            if db.in_transaction():return unavailable(503)
            conn=db.connection(execution_options={'isolation_level':'REPEATABLE READ'})
            conn.exec_driver_sql('SET TRANSACTION READ ONLY')
        with db.no_autoflush:
            payload=service.receipt_projection(db,business_date)
        body=JSONResponse(payload,headers={'Cache-Control':'private, no-store'})
        if len(body.body)>524288:return unavailable(503)
        return body
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,ArithmeticError,SQLAlchemyError):
        return unavailable(503)
