"""Owner-only pool cash proof; no full payment reconciliation or posting."""
from datetime import date
from fastapi import APIRouter, Depends, Header, Response
from sqlalchemy.orm import Session
from app.api.deps import get_current_user
from app.db.database import get_db
from app.models.pool_cash_certification import PoolFirstEntryEvidence
from app.services import pool_cash_certification as service

router=APIRouter()

def operator(response:Response,user=Depends(get_current_user),x_pool_cash_operator:str|None=Header(default=None)):
    response.headers['Cache-Control']='no-store, private'
    if x_pool_cash_operator!=str(user.id):
        service.lane.fail(409,'Account changed. Reopen pool cash proof.')
    return user

@router.get('/owner/{business_date}')
def day(business_date:date,db:Session=Depends(get_db),user=Depends(operator)):
    return service.day_status(db,user,business_date)

@router.post('/owner/receipt/{transaction_id}')
def entry(transaction_id:int,payload:service.EntryProof,db:Session=Depends(get_db),user=Depends(operator)):
    return service.save_entry(db,user,transaction_id,payload)

@router.post('/owner/close')
def close(payload:service.CloseProof,db:Session=Depends(get_db),user=Depends(operator)):
    return service.close_day(db,user,payload)

@router.get('/owner/receipt-proof/{entry_id}/photo')
def photo(entry_id:int,db:Session=Depends(get_db),user=Depends(operator)):
    # Read scope first, before revealing whether an evidence row exists.
    if __import__('os').getenv('ACCOUNTING_POOL_CASH_CERTIFICATION_ENABLED')!='true':
        service.lane.fail(404,'Pool cash proof unavailable.')
    service.lane.reviewer(service.lane.config(),user)
    row=db.get(PoolFirstEntryEvidence,entry_id)
    if row is None:service.lane.fail(404,'Receipt proof unavailable.')
    service.scope(db,user,date.fromisoformat(row.business_date))
    service.require(service.sha256(row.photo_bytes).hexdigest()==row.photo_sha256)
    suffix='jpg' if row.photo_mime=='image/jpeg' else 'png'
    return Response(row.photo_bytes,media_type=row.photo_mime,headers={
        'Cache-Control':'no-store, private','Content-Disposition':f'attachment; filename="pool-receipt-{entry_id}.{suffix}"',
        'X-Content-Type-Options':'nosniff'})
