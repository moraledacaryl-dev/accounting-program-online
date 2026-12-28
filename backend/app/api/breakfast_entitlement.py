import os,hmac
from datetime import date
from fastapi import APIRouter,Depends,Header,HTTPException,Response
from sqlalchemy.orm import Session
from app.api.deps import get_current_user,require_permissions
from app.api.reception_transactions import allowed_user_ids
from app.services.auth_service import is_integration_username
from app.core.settings import settings,looks_like_placeholder_secret
from app.db.database import get_db
from app.models.entities import BreakfastAllowance, Booking
from app.services import breakfast_plans as plans
from app.services.breakfast_entitlement import ConfirmAllowance,Reserve,Link,EntitlementConflict,BreakfastQuoteChanged,BreakfastPlanChanged,confirm,reserve,link,state,eligible_booking,additional_price,price_text,legacy_breakfast_evidence

router=APIRouter()

def configured_key():
    key=os.getenv('ACCOUNTING_POS_BREAKFAST_KEY','').strip()
    existing={str(value or '').strip() for value in (settings.integration_receive_secret,settings.secret_key,getattr(settings,'accounting_staff_purchase_key',None),os.getenv('ACCOUNTING_PARENT_POOL_PAYMENTS_KEY',''))}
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


# Named Reception and Security planning only. Never grant bookings.view/edit
# or let a named employee confirm the entitlement, settle or redeem an order.
def staff_planning_actor(user=Depends(get_current_user), x_planning_operator: str | None = Header(default=None)):
    reception_raw=os.getenv('ACCOUNTING_BREAKFAST_RECEPTION_USER_IDS','')
    security_raw=os.getenv('ACCOUNTING_BREAKFAST_SECURITY_USER_IDS','')
    reception=allowed_user_ids(reception_raw)
    security=allowed_user_ids(security_raw)
    if (os.getenv('ACCOUNTING_BREAKFAST_STAFF_PLANNING_ENABLED')!='true'
            or (reception_raw and not reception) or (security_raw and not security)
            or reception & security or not user.is_active or user.must_change_password
            or user.role in {'owner','admin'} or is_integration_username(user.username)
            or user.id not in reception | security):
        raise HTTPException(403,'Breakfast planning access is not verified for this account.',headers={'Cache-Control':'no-store'})
    # The session remains authoritative. The page can only narrow its own use.
    if x_planning_operator != str(user.id):
        raise HTTPException(409, 'Account changed. Reopen breakfast choices.',
                            headers={'Cache-Control':'no-store'})
    return user


def staff_planning_ready(day):
    key=configured_key()
    if not key or not plans.enabled() or not plans.planning_day(day):
        raise HTTPException(503,'Breakfast planning is unavailable for this date.',headers={'Cache-Control':'no-store'})
    return key


def staff_allowance(db,a,b,day):
    if (not a or not eligible_booking(b,day) or a.included_count>int(b.breakfast_included or 0)
            or legacy_breakfast_evidence(db,b.id,day)):
        return None
    snapshot=state(db,a)
    return {k:snapshot[k] for k in ('booking_id','service_date','included_count','included_remaining',
                                     'used_slots','available_included_slots','confirmed')} | {'room_name':b.room_name}


@router.get('/staff-planning/{service_date}')
def staff_planning_rooms(service_date:date,response:Response,db:Session=Depends(get_db),
                         user=Depends(staff_planning_actor)):
    staff_planning_ready(service_date)
    response.headers['Cache-Control']='no-store'
    rows=db.query(BreakfastAllowance,Booking).join(Booking,BreakfastAllowance.booking_id==Booking.id).filter(
        BreakfastAllowance.service_date==service_date.isoformat()).order_by(Booking.room_name,Booking.id).all()
    return {'service_date':service_date.isoformat(),'rooms':[item for a,b in rows
             if (item:=staff_allowance(db,a,b,service_date)) is not None]}


@router.get('/staff-planning/{booking_id}/{service_date}')
def staff_planning_choices(booking_id:int,service_date:date,response:Response,db:Session=Depends(get_db),
                           user=Depends(staff_planning_actor)):
    key=staff_planning_ready(service_date)
    response.headers['Cache-Control']='no-store'
    a=db.query(BreakfastAllowance).filter_by(booking_id=booking_id,service_date=service_date.isoformat()).first()
    b=db.get(Booking,booking_id)
    if not staff_allowance(db,a,b,service_date):
        raise HTTPException(404,'No confirmed eligible breakfast allowance.',headers={'Cache-Control':'no-store'})
    def projection():
        menu=plans.catalog(key)
        meals=[]
        for item in menu['meals']:
            if (not isinstance(item,dict) or type(item.get('catalog_item_id')) is not int
                    or item['catalog_item_id']<=0 or not isinstance(item.get('name'),str)
                    or not item['name'].strip()):
                raise ValueError('Breakfast menu is unavailable.')
            meals.append({'catalog_item_id':item['catalog_item_id'],'name':item['name']})
        return {'plans':plans.read(db,booking_id,service_date),'catalog':{'meals':meals,'drinks':plans.DRINKS}}
    return respond(db,projection)


@router.put('/staff-planning/{booking_id}/{service_date}')
def staff_planning_save(booking_id:int,service_date:date,payload:plans.Plan,response:Response,db:Session=Depends(get_db),
                        user=Depends(staff_planning_actor)):
    key=staff_planning_ready(service_date)
    response.headers['Cache-Control']='no-store'
    # save() locks and revalidates the booking and slot; no client actor, prices,
    # register, financial account or actual reservation fields are accepted.
    return respond(db,lambda:plans.save(db,booking_id,service_date,payload,user.username,
                           plans.catalog(key) if not payload.cancel else {},audit_actor=user))
