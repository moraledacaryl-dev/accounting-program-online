"""Date-specific plans are preparation information, never a redemption or financial event."""
import os
import json
import http.client
from datetime import date, timedelta
from urllib.parse import urlsplit
from typing import Literal
from pydantic import Field, StrictInt
from app.models.entities import BreakfastPlanSlot, BreakfastGuestSlot, BreakfastReservation, BreakfastAllowance, Booking
from app.core.business_clock import business_today
from app.services.audit_service import record_audit
from app.services.breakfast_entitlement import StrictModel, EntitlementConflict, locked_booking, allowance_for, eligible_booking, legacy_breakfast_evidence

Drink = Literal['brewed_coffee','sikwate']
DRINKS = {'brewed_coffee':'Brewed coffee','sikwate':'Sikwate'}

def enabled():
    return os.getenv('ACCOUNTING_BREAKFAST_PRESELECTION_ENABLED','').lower() == 'true'

def planning_day(day):
    today = date.fromisoformat(business_today())
    return today <= day <= today + timedelta(days=1)

class Plan(StrictModel):
    guest_slot: StrictInt = Field(ge=1,le=100)
    expected_revision: StrictInt = Field(ge=0)
    catalog_item_id: StrictInt | None = Field(default=None,gt=0)
    drink_choice: Drink | None = None
    note: str = Field(default='',max_length=500)
    cancel: bool = False

def catalog(key):
    url = os.getenv('ACCOUNTING_BREAKFAST_POS_CATALOG_URL','').strip().rstrip('/')
    try:
        u=urlsplit(url)
        if u.scheme!='http' or u.hostname not in {'127.0.0.1','localhost','::1'} or not u.port or u.username or u.password or u.path or u.query or u.fragment:raise ValueError
        # Production uses the standard library: scoped direct loopback only,
        # without proxy settings or redirects, with bounded response bytes.
        connection=http.client.HTTPConnection(u.hostname,u.port,timeout=8)
        try:
            connection.request('GET','/api/breakfast/service/planning-catalog',headers={'X-Breakfast-Service-Key':key})
            response=connection.getresponse()
            if response.status!=200:raise ValueError
            raw=response.read(1_000_001)
            if len(raw)>1_000_000:raise ValueError
            result=json.loads(raw)
            if not isinstance(result,dict) or not isinstance(result.get('meals'),list) or result.get('drinks')!=DRINKS:raise ValueError
            return result
        finally:
            connection.close()
    except (ValueError,TypeError,OSError,http.client.HTTPException):raise ValueError('Breakfast menu is unavailable. No plan was changed.') from None

def plan_rows(db,a):
    return db.query(BreakfastPlanSlot).filter_by(allowance_id=a.id).order_by(BreakfastPlanSlot.guest_slot).all()

def view(db,p,day):
    reservation=db.get(BreakfastReservation,p.reservation_id) if p.reservation_id else None
    status=('ticketed' if reservation.pos_order_uuid else 'reserved') if reservation else ('expired' if p.status=='planned' and day<date.fromisoformat(business_today()) else p.status)
    return {'id':p.id,'guest_slot':p.guest_slot,'catalog_item_id':p.catalog_item_id,'meal_name':p.meal_name,'drink_choice':p.drink_choice,'note':p.note,'revision':p.revision,'status':status}

def read(db,booking_id,day):
    a=allowance_for(db,booking_id,day)
    return [view(db,p,day) for p in plan_rows(db,a)] if a else []

def save(db,booking_id,day,payload,user,menu,*,audit_actor=None):
    if not enabled() or not planning_day(day):raise ValueError('Choose today or tomorrow for breakfast planning.')
    b=locked_booking(db,booking_id,day)
    a=allowance_for(db,booking_id,day)
    if not a or a.included_count>int(b.breakfast_included or 0) or legacy_breakfast_evidence(db,b.id,day):
        raise EntitlementConflict('Confirm and reconcile this morning allowance first.')
    if db.query(BreakfastGuestSlot).filter_by(allowance_id=a.id,guest_slot=payload.guest_slot).first():
        raise EntitlementConflict('This guest already has an order.')
    row=db.query(BreakfastPlanSlot).filter_by(allowance_id=a.id,guest_slot=payload.guest_slot).with_for_update().first()
    if row and row.reservation_id:raise EntitlementConflict('This guest already has an order.')
    if payload.cancel:
        if not row:raise ValueError('No plan to cancel.')
        same=row.status=='cancelled'
    else:
        item=next((i for i in menu.get('meals',[]) if i['catalog_item_id']==payload.catalog_item_id),None)
        if not item or payload.drink_choice not in DRINKS:raise ValueError('Select an available meal and one included drink.')
        same=row and row.status=='planned' and (row.catalog_item_id,row.drink_choice,row.note)==(payload.catalog_item_id,payload.drink_choice,payload.note)
    if same:return view(db,row,day)
    if payload.expected_revision!=(row.revision if row else 0):raise EntitlementConflict('Plan changed. Refresh before editing.')
    before = {**view(db,row,day), 'booking_id':booking_id, 'service_date':day.isoformat()} if row else None
    if not row:
        row=BreakfastPlanSlot(allowance_id=a.id,guest_slot=payload.guest_slot,revision=0)
        db.add(row)
    if payload.cancel:row.status='cancelled'
    else:
        row.catalog_item_id=payload.catalog_item_id
        row.meal_name=item['name']
        row.drink_choice=payload.drink_choice
        row.note=payload.note
        row.status='planned'
    row.revision+=1
    row.updated_by=user
    # Append each accepted revision in the same transaction as the plan.
    # An unchanged retry above must not generate a second event.
    db.flush()
    after = {**view(db,row,day), 'booking_id':booking_id, 'service_date':day.isoformat()}
    if audit_actor is None:
        from types import SimpleNamespace
        audit_actor = SimpleNamespace(username=user)
    record_audit(db, entity_type='breakfast_plan_slot', entity_id=row.id,
                 action='cancelled' if payload.cancel else ('updated' if before else 'created'),
                 user=audit_actor, before=before, after=after, source_app='accounting',
                 correlation_id=f'breakfast-plan:{row.id}:{row.revision}')
    db.commit()
    return view(db,row,day)

def prep(db,day):
    if not enabled() or not planning_day(day):raise ValueError('Choose today or tomorrow.')
    rows=db.query(BreakfastPlanSlot,BreakfastAllowance,Booking).join(BreakfastAllowance,BreakfastPlanSlot.allowance_id==BreakfastAllowance.id).join(Booking,BreakfastAllowance.booking_id==Booking.id).filter(BreakfastAllowance.service_date==day.isoformat(),BreakfastPlanSlot.status=='planned',BreakfastPlanSlot.reservation_id.is_(None)).all()
    return [view(db,p,day) for p,a,b in rows if eligible_booking(b,day) and a.included_count<=int(b.breakfast_included or 0) and not legacy_breakfast_evidence(db,b.id,day)]
