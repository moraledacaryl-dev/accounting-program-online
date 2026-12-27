import os,hmac
from datetime import date
from fastapi import APIRouter,Depends,Header,HTTPException
from sqlalchemy.orm import Session
from app.api.deps import require_permissions
from app.core.settings import settings,looks_like_placeholder_secret
from app.db.database import get_db
from app.models.entities import BreakfastAllowance, Booking
from app.services import breakfast_plans as plans
from app.services.breakfast_entitlement import ConfirmAllowance,Reserve,Link,EntitlementConflict,BreakfastQuoteChanged,BreakfastPlanChanged,confirm,reserve,link,state,eligible_booking,additional_price,price_text

router=APIRouter()

def configured_key():
    key=os.getenv('ACCOUNTING_POS_BREAKFAST_KEY','').strip()
    existing={settings.integration_receive_secret,settings.secret_key,getattr(settings,'accounting_staff_purchase_key',None)}
    return key if len(key)>=32 and not looks_like_placeholder_secret(key) and key not in existing else None

def require_service_key(x_breakfast_service_key: str|None=Header(default=None,alias='X-Breakfast-Service-Key')):
    key=configured_key()
    if not key:raise HTTPException(503,'Breakfast connection is not configured.')
    if not x_breakfast_service_key or not hmac.compare_digest(key,x_breakfast_service_key):
        raise HTTPException(401,'Invalid breakfast service credential.')

def respond(db,action):
    try:return action()
    except BreakfastQuoteChanged as e:db.rollback();raise HTTPException(409, {'code':'breakfast_quote_changed','message':str(e)})
    except BreakfastPlanChanged as e:db.rollback();raise HTTPException(409,{'code':'breakfast_plan_changed','message':str(e)})
    except EntitlementConflict as e:db.rollback();raise HTTPException(409,str(e))
    except ValueError as e:db.rollback();raise HTTPException(400,str(e))

@router.put('/allowances/{booking_id}/{service_date}')
def confirm_allowance(booking_id:int,service_date:date,payload:ConfirmAllowance,db:Session=Depends(get_db),user=Depends(require_permissions('bookings.edit'))):
    if not configured_key():raise HTTPException(503,'Breakfast connection is not configured; no allowance changed.')
    return respond(db,lambda:{**confirm(db,booking_id,service_date,payload,user.username),'configured':True,'planning_enabled':plans.enabled()})

@router.get('/allowances/{booking_id}/{service_date}')
def get_allowance(booking_id:int,service_date:date,db:Session=Depends(get_db),user=Depends(require_permissions('bookings.view'))):
    a=db.query(BreakfastAllowance).filter_by(booking_id=booking_id,service_date=service_date.isoformat()).first()
    result=state(db,a) if a else {'confirmed':False,'booking_id':booking_id,'service_date':service_date.isoformat(),'additional_price':price_text(additional_price(db))}
    return {**result,'configured':bool(configured_key()),'planning_enabled':plans.enabled()}

@router.get('/service/allowances/{service_date}',dependencies=[Depends(require_service_key)])
def service_allowances(service_date:date,db:Session=Depends(get_db)):
    rows=db.query(BreakfastAllowance,Booking).join(Booking,BreakfastAllowance.booking_id==Booking.id).filter(BreakfastAllowance.service_date==service_date.isoformat()).all()
    return [{**state(db,a),'room_name':b.room_name,'plans':plans.read(db,b.id,service_date) if plans.enabled() else []} for a,b in rows if eligible_booking(b,service_date) and a.included_count<=int(b.breakfast_included or 0)]

@router.post('/service/reserve',dependencies=[Depends(require_service_key)])
def reserve_slots(payload:Reserve,db:Session=Depends(get_db)):
    return respond(db,lambda:reserve(db,payload))

@router.post('/service/link/{request_id}',dependencies=[Depends(require_service_key)])
def link_order(request_id:str,payload:Link,db:Session=Depends(get_db)):
    return respond(db,lambda:link(db,request_id,payload))

@router.get('/plans/{booking_id}/{service_date}')
def get_plans(booking_id:int,service_date:date,db:Session=Depends(get_db),user=Depends(require_permissions('bookings.view'))):
    if not plans.enabled() or not configured_key():raise HTTPException(503,'Breakfast planning is not configured.')
    return respond(db,lambda:{'plans':plans.read(db,booking_id,service_date),'catalog':plans.catalog(configured_key())})

@router.put('/plans/{booking_id}/{service_date}')
def put_plan(booking_id:int,service_date:date,payload:plans.Plan,db:Session=Depends(get_db),user=Depends(require_permissions('bookings.edit'))):
    if not plans.enabled() or not configured_key():raise HTTPException(503,'Breakfast planning is not configured.')
    return respond(db,lambda:plans.save(db,booking_id,service_date,payload,user.username,plans.catalog(configured_key()) if not payload.cancel else {},audit_actor=user))

@router.get('/service/plans/{service_date}',dependencies=[Depends(require_service_key)])
def service_plans(service_date:date,db:Session=Depends(get_db)):
    return respond(db,lambda:plans.prep(db,service_date))
