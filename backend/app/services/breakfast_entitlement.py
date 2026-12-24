"""Booking/day/guest-slot authority only. Never creates journal, cash, folio or stock entries."""
from datetime import date
import hashlib, json, uuid
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy.exc import IntegrityError
from app.models.entities import Booking, BreakfastAllowance, BreakfastReservation, BreakfastGuestSlot, RoomBreakfastLog
from app.core.business_clock import business_today

class EntitlementConflict(ValueError): pass
class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')

class ConfirmAllowance(StrictModel):
    included_count: StrictInt = Field(ge=0, le=100)
    confirmed: Literal[True]

class Choice(StrictModel):
    guest_slot: StrictInt = Field(ge=1, le=100)
    charge_kind: Literal['included','additional']
    catalog_item_id: StrictInt = Field(gt=0)
    note: str = Field(default='',max_length=500)
    modifiers: list[dict] = Field(default_factory=list,max_length=30)

class Extra(StrictModel):
    catalog_item_id: StrictInt = Field(gt=0)
    quantity: StrictInt = Field(ge=1,le=100)
    note: str = Field(default='',max_length=500)
    modifiers: list[dict] = Field(default_factory=list,max_length=30)

class Reserve(StrictModel):
    client_request_id: str
    booking_id: StrictInt = Field(gt=0)
    service_date: date
    actor_id: StrictInt = Field(gt=0)
    choices: list[Choice] = Field(min_length=1,max_length=100)
    extras: list[Extra] = Field(default_factory=list,max_length=100)
    @field_validator('client_request_id')
    @classmethod
    def request_id(cls,v):
        try: key=uuid.UUID(v)
        except (ValueError,TypeError): raise ValueError('A stable UUID4 request ID is required.')
        if key.version!=4 or str(key)!=v.lower():raise ValueError('A stable UUID4 request ID is required.')
        return str(key)

class Link(StrictModel):
    pos_order_uuid: str
    pos_order_no: str = Field(min_length=1,max_length=120)

def order_identity(request_id):
    return str(uuid.uuid5(uuid.NAMESPACE_URL,f'hidden-oasis-pos/order-create/{request_id}'))

def locked_booking(db, booking_id, service_date, *, current=False):
    b=db.query(Booking).filter(Booking.id==booking_id).with_for_update().populate_existing().first()
    if not b or b.status not in {'confirmed','checked_in'}:
        raise ValueError('A confirmed or checked-in booking is required.')
    try:
        start=date.fromisoformat(str(b.check_in)[:10]);end=date.fromisoformat(str(b.check_out)[:10])
    except ValueError: raise ValueError('Booking must have verified stay dates.') from None
    if not start<=service_date<=end: raise ValueError('Service date is outside the verified stay.')
    if current and service_date.isoformat()!=business_today():raise ValueError('Breakfast orders require today’s explicitly confirmed service date.')
    return b

def allowance_for(db,booking_id,service_date):
    return db.query(BreakfastAllowance).filter_by(booking_id=booking_id,service_date=service_date.isoformat()).with_for_update().first()

def state(db,a):
    used=db.query(BreakfastGuestSlot).filter_by(allowance_id=a.id).order_by(BreakfastGuestSlot.guest_slot).all()
    occupied={r.guest_slot for r in used}
    return {'booking_id':a.booking_id,'service_date':a.service_date,'included_count':a.included_count,
            'included_remaining':len(set(range(1,a.included_count+1))-occupied),'used_slots':sorted(occupied),
            'available_included_slots':[slot for slot in range(1,a.included_count+1) if slot not in occupied],
            'additional_price':200,'confirmed':True}

def legacy_breakfast_evidence(db,booking_id,service_date):
    # Historical logs use loose strings. Normalize known ISO date/timestamp
    # variants; an unknown date must be reconciled rather than assumed absent.
    for (raw,) in db.query(RoomBreakfastLog.meal_date).filter_by(booking_id=booking_id).all():
        try:
            prior=date.fromisoformat(str(raw or '').strip()[:10])
        except ValueError:
            return True
        if prior==service_date:
            return True
    return False

def confirm(db,booking_id,service_date,payload,user):
    b=locked_booking(db,booking_id,service_date)
    if payload.included_count>int(b.breakfast_included or 0):raise ValueError('Confirmed count exceeds the booking’s recorded included breakfast count.')
    if legacy_breakfast_evidence(db,booking_id,service_date):
        raise EntitlementConflict('Legacy breakfast evidence exists for this date. Reconcile it before creating an allowance.')
    a=allowance_for(db,booking_id,service_date)
    if a:
        if a.included_count==payload.included_count:return state(db,a)
        if db.query(BreakfastReservation).filter_by(allowance_id=a.id).first():
            raise EntitlementConflict('Breakfast slots are already reserved. Reconcile existing orders; do not change the confirmed allowance.')
        a.included_count=payload.included_count;a.confirmed_by=user
    else:
        a=BreakfastAllowance(booking_id=booking_id,service_date=service_date.isoformat(),included_count=payload.included_count,confirmed_by=user)
        db.add(a)
    db.commit();return state(db,a)

def reservation_view(db,row):
    payload=json.loads(row.request_json)
    a=db.get(BreakfastAllowance,row.allowance_id)
    b=db.get(Booking,a.booking_id)
    return {'booking_key':b.external_booking_id or f'accounting:{b.id}','room_name':b.room_name,'reservation_id':row.id,'booking_id':a.booking_id,'service_date':a.service_date,
            'choices':[{**c,'base_price':0 if c['charge_kind']=='included' else 200} for c in payload['choices']],
            'extras':payload['extras'],'base_total':sum(200 for c in payload['choices'] if c['charge_kind']=='additional'),
            'pos_order_uuid':row.pos_order_uuid,'pos_order_no':row.pos_order_no,'state':'linked' if row.pos_order_uuid else 'reserved'}

def replay_view(db,row,payload,digest):
    if row.request_digest!=digest:raise EntitlementConflict('Breakfast request ID was used with different details.')
    if not row.pos_order_uuid:
        # Pending reservation is not perpetual permission to create a new
        # ticket after checkout/cancellation or a different business date.
        locked_booking(db,payload.booking_id,payload.service_date,current=True)
    return reservation_view(db,row)

def reserve(db,payload):
    data=payload.model_dump(mode='json');raw=json.dumps(data,sort_keys=True,separators=(',',':'),allow_nan=False)
    digest=hashlib.sha256(raw.encode()).hexdigest()
    # Identity is immutable, including actor, choices and notes.
    old=db.get(BreakfastReservation,payload.client_request_id)
    if old:
        return replay_view(db,old,payload,digest)
    b=locked_booking(db,payload.booking_id,payload.service_date,current=True)
    a=allowance_for(db,b.id,payload.service_date)
    if not a:raise ValueError('Reception must explicitly confirm this booking’s allowance for today.')
    if a.included_count>int(b.breakfast_included or 0):raise EntitlementConflict('Booking allowance changed; owner/reception must reconcile before ordering.')
    if legacy_breakfast_evidence(db,b.id,payload.service_date):raise EntitlementConflict('Legacy breakfast evidence requires reconciliation.')
    old=db.get(BreakfastReservation,payload.client_request_id)
    if old:
        return replay_view(db,old,payload,digest)
    slots=[c.guest_slot for c in payload.choices]
    if len(set(slots))!=len(slots):raise ValueError('Choose each guest slot once.')
    current_slots={r.guest_slot for r in db.query(BreakfastGuestSlot).filter_by(allowance_id=a.id).all()}
    if current_slots.intersection(slots):raise EntitlementConflict('A guest slot has already been reserved. Check the original order.')
    for c in payload.choices:
        expected='included' if c.guest_slot<=a.included_count else 'additional'
        if c.charge_kind!=expected:raise ValueError('Guest slot does not match the confirmed included/additional count.')
    row=BreakfastReservation(id=payload.client_request_id,allowance_id=a.id,request_digest=digest,request_json=raw,actor_id=payload.actor_id)
    try:
        db.add(row);db.flush()
        db.add_all(BreakfastGuestSlot(allowance_id=a.id,reservation_id=row.id,guest_slot=c.guest_slot,charge_kind=c.charge_kind) for c in payload.choices)
        db.commit()
    except IntegrityError:
        db.rollback();old=db.get(BreakfastReservation,payload.client_request_id)
        if old and old.request_digest==digest:return replay_view(db,old,payload,digest)
        raise EntitlementConflict('Breakfast guest slot or request was reserved concurrently. Check the original order.') from None
    return reservation_view(db,row)

def link(db,request_id,payload):
    row=db.query(BreakfastReservation).filter_by(id=request_id).with_for_update().first()
    if not row:raise ValueError('Breakfast reservation not found.')
    if payload.pos_order_uuid!=order_identity(request_id):raise EntitlementConflict('POS order identity is not the reserved request.')
    if row.pos_order_uuid and (row.pos_order_uuid!=payload.pos_order_uuid or row.pos_order_no!=payload.pos_order_no):
        raise EntitlementConflict('Breakfast reservation already linked to different order evidence.')
    row.pos_order_uuid=payload.pos_order_uuid;row.pos_order_no=payload.pos_order_no
    db.commit();return reservation_view(db,row)
