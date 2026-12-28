"""Default-off named Reception evidence endpoints; no generic cashflow grants."""
from datetime import date
from typing import Literal
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.db.database import get_db
from app.services import reception_payment_observation as service

router = APIRouter()
Status = Literal['unconfirmed','discrepancy','received_pending_posting','linked_existing']
Method = Literal['bank_transfer','gcash']


def same_operator(user=Depends(get_current_user), x_payment_operator: str | None=Header(default=None)):
    # This is an additional stale-tab guard, not an authorization credential.
    if x_payment_operator != str(user.id):
        raise HTTPException(409, 'Account changed. Reopen payment evidence.', headers={'Cache-Control':'no-store, private'})
    return user


def private(response):
    response.headers['Cache-Control']='no-store, private'


@router.post('/submit')
def submit(payload: service.PaymentInput, response: Response,
           db: Session=Depends(get_db), user=Depends(same_operator)):
    private(response)
    return service.submit_observation(db,user.id,payload)


@router.get('/own')
def own(response: Response, status: Status | None=None, method: Method | None=None,
        start: date | None=None, end: date | None=None,
        offset: int=Query(0,ge=0), limit: int=Query(50,ge=1,le=100),
        db: Session=Depends(get_db), user=Depends(same_operator)):
    private(response)
    return service.list_observations(db,user.id,status=status,method=method,start=start,end=end,offset=offset,limit=limit)


@router.get('/owner')
def owner(response: Response,status: Status | None=None, method: Method | None=None,
          start: date | None=None,end: date | None=None,
          offset: int=Query(0,ge=0),limit: int=Query(50,ge=1,le=100),
          db: Session=Depends(get_db),user=Depends(same_operator)):
    private(response)
    return service.list_observations(db,user.id,owner=True,status=status,method=method,start=start,end=end,offset=offset,limit=limit)


@router.get('/destinations')
def staff_destinations(response: Response,db: Session=Depends(get_db),user=Depends(same_operator)):
    private(response)
    return service.staff_destinations(db,user.id)


@router.get('/owner/destinations')
def destinations(response: Response,db: Session=Depends(get_db),user=Depends(same_operator)):
    private(response)
    return service.owner_destinations(db,user.id)


@router.get('/owner/{observation_id}')
def detail(observation_id: int,response: Response,db: Session=Depends(get_db),user=Depends(same_operator)):
    private(response)
    return service.owner_detail(db,user.id,observation_id)


@router.post('/owner/{observation_id}/review')
def review(observation_id: int,payload: service.DecisionInput,response: Response,
           db: Session=Depends(get_db),user=Depends(same_operator)):
    private(response)
    return service.review_observation(db,user.id,observation_id,payload)


@router.get('/{observation_id}/photo')
def photo(observation_id: int,owner_view: bool=False,db: Session=Depends(get_db),user=Depends(get_current_user)):
    content,mime=service.photo_for_actor(db,user.id,observation_id,owner=owner_view)
    suffix='jpg' if mime=='image/jpeg' else 'png'
    return Response(content=content,media_type=mime,headers={
        'Cache-Control':'no-store, private',
        'Content-Disposition':f'attachment; filename="receipt-{observation_id}.{suffix}"',
        'X-Content-Type-Options':'nosniff',
    })
