"""Named Daily Cash intake and independent review; no generic role grants."""
from fastapi import APIRouter, Depends, Header, Response
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.database import get_db
from app.services import daily_cash_lane as service, pool_tariff

router=APIRouter()

def operator(response: Response,user=Depends(get_current_user),x_daily_cash_operator: str|None=Header(default=None)):
    response.headers['Cache-Control']='no-store, private'
    if x_daily_cash_operator!=str(user.id):
        service.fail(409,'Account changed. Reopen daily cash.')
    return user

@router.get('/today')
def today(db: Session=Depends(get_db), user=Depends(operator)):
    scope=service.config()
    if user.role=='owner':
        return service.owner_scope(db,scope,user)
    return service.own_scope(db,scope,user)

@router.post('/submit')
def submit(payload: service.EntryInput,db: Session=Depends(get_db),user=Depends(operator)):
    return service.submit(db,service.config(),user,payload)

@router.post('/owner/{transaction_id}/review')
def review(transaction_id: int,payload: service.ReviewInput,db: Session=Depends(get_db),user=Depends(operator)):
    return service.owner_review(db,service.config(),user,transaction_id,payload)


@router.post('/owner/pool-tariff')
def schedule_pool_tariff(payload: pool_tariff.Change, db: Session=Depends(get_db), user=Depends(operator)):
    scope = service.config()
    service.reviewer(scope, user)
    if not pool_tariff.enabled():
        service.fail(404, 'Pool rates are not enabled.')
    pool = service.account(db, scope, 'pool_money', lock=True)
    service.category(db, scope, 'pool_sales')
    return pool_tariff.save(db, pool.id, user, payload)
