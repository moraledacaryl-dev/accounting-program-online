from fastapi import APIRouter,Depends,Header,Response
from sqlalchemy.orm import Session
from app.api.deps import get_current_user
from app.db.database import get_db
from app.services import cash_custody as service

router=APIRouter()
def operator(response:Response,user=Depends(get_current_user),x_cash_custody_operator:str|None=Header(default=None)):
    response.headers['Cache-Control']='no-store, private'
    if x_cash_custody_operator!=str(user.id):service.shared.fail(409,'Account changed. Reopen cash counts.')
    return user
@router.get('/today')
def today(db:Session=Depends(get_db),user=Depends(operator)):
    return service.today(db,service.scope(),user)
@router.post('/open')
def open_box(payload:service.Opening,db:Session=Depends(get_db),user=Depends(operator)):
    return service.open_box(db,service.scope(),user,payload)
@router.post('/{ident}/close')
def close_box(ident:int,payload:service.Actual,db:Session=Depends(get_db),user=Depends(operator)):
    return service.close_box(db,service.scope(),user,ident,payload)
@router.post('/{ident}/review')
def review(ident:int,payload:service.Review,db:Session=Depends(get_db),user=Depends(operator)):
    return service.review(db,service.scope(),user,ident,payload)
