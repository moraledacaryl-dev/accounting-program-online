from fastapi import APIRouter,Depends,Header,Response,Query
from sqlalchemy.orm import Session
from app.api.deps import get_current_user
from app.db.database import get_db
from app.services import historical_cash_evidence as svc
router=APIRouter()
def actor(response:Response,user=Depends(get_current_user),x_historical_cash_operator:str|None=Header(default=None)):
    response.headers['Cache-Control']='no-store, private'
    svc.owner(user)
    if x_historical_cash_operator!=str(user.id):svc.fail(409,'Account changed. Reopen historical cash review.')
    return user
@router.get('/')
def view(offset:int=Query(0,ge=0),limit:int=Query(50,ge=1,le=100),db:Session=Depends(get_db),user=Depends(actor)):
    return svc.listing(db,user,offset,limit)
@router.post('/stage')
def stage(payload:svc.Batch,db:Session=Depends(get_db),user=Depends(actor)):
    return svc.stage(db,user,payload)
@router.post('/{id}/review')
def review(id:int,payload:svc.Review,db:Session=Depends(get_db),user=Depends(actor)):
    return svc.review(db,user,id,payload)
