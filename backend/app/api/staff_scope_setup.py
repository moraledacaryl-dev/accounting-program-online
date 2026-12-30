from app.api.reception_readiness import reception_checks
from fastapi import APIRouter,Depends,Header,Response
from sqlalchemy.orm import Session
from app.api.deps import get_current_user
from app.db.database import get_db
from app.services import staff_scope_setup as svc
router=APIRouter()
def actor(response:Response,user=Depends(get_current_user),x_staff_scope_operator:str|None=Header(default=None)):
    response.headers['Cache-Control']='no-store, private'
    svc.accounts.owner(user)
    if x_staff_scope_operator!=str(user.id):svc.accounts.fail(409,'Account changed. Reopen staff scope review.')
    return user
@router.get('/readiness')
def view(db:Session=Depends(get_db),user=Depends(actor)):
    data = svc.readiness(db, user)
    data['reception_setup'] = reception_checks(db, user, data)
    return data
@router.post('/review')
def review(payload:svc.Review,db:Session=Depends(get_db),user=Depends(actor)):return svc.create_review(db,user,payload)
