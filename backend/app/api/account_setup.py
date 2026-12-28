"""Review account identities without editing existing financial records."""
from fastapi import APIRouter,Depends,Header,Response
from sqlalchemy.orm import Session
from app.api.deps import get_current_user
from app.db.database import get_db
from app.services import account_setup as svc
router=APIRouter()
def actor(response:Response,user=Depends(get_current_user),x_account_setup_operator:str|None=Header(default=None)):
    response.headers['Cache-Control']='no-store, private'
    svc.owner(user)
    if x_account_setup_operator!=str(user.id):svc.fail(409,'Account changed. Reopen owner setup.')
    return user
@router.get('/review')
def view(db:Session=Depends(get_db),user=Depends(actor)):return svc.view(db,user)
@router.post('/draft')
def draft(payload:svc.DraftInput,db:Session=Depends(get_db),user=Depends(actor)):return svc.create_draft(db,user,payload)
@router.post('/review-existing')
def review(payload:svc.ReviewInput,db:Session=Depends(get_db),user=Depends(actor)):return svc.review_existing(db,user,payload)
