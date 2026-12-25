"""Booking/day/guest-slot authority only. Never creates journal, cash, folio or stock entries."""
from datetime import date
from decimal import Decimal
import hashlib, json, uuid
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy.exc import IntegrityError
from app.models.entities import Booking, BreakfastAllowance, BreakfastReservation, BreakfastGuestSlot, RoomBreakfastLog
from app.core.business_clock import business_today
from app.services.system_settings_service import guest_charge_settings

class EntitlementConflict(ValueError): pass
class BreakfastQuoteChanged(ValueError): pass
class BreakfastPlanChanged(ValueError): pass
QUOTE_CHANGED = 'Breakfast price changed. Refresh and review before sending. No reservation was created.'
LEGACY_ADDITIONAL_PRICE = Decimal('200.00')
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
    drink_choice: Literal['brewed_coffee','sikwate'] | None = None
    plan_revision: StrictInt | None = Field(default=None,ge=1)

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
    expected_additional_price: Decimal | None = Field(default=None, ge=0, le=1000000, decimal_places=2)
    @field_validator('expected_additional_price')
    @classmethod
    def normalize_price(cls,value):
        return value.quantize(Decimal('0.01')) if value is not None else None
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

def eligible_booking(b, service_date):
    if not b or b.status not in {'confirmed','checked_in','checked_out'}:return False
    try:
        start=date.fromisoformat(str(b.check_in)[:10]);end=date.fromisoformat(str(b.check_out)[:10])
    except ValueError:return False
    # Each overnight stay has one allowance per morning, excluding arrival day.
    # A checked-out booking remains eligible only on today's exact departure morning.
    if not start<service_date<=end:return False
    if b.status=='checked_out' and (service_date!=end or service_date.isoformat()!=business_today()):return False
    return True

def locked_booking(db, booking_id, service_date, *, current=False):
    b=db.query(Booking).filter(Booking.id==booking_id).with_for_update().populate_existing().first()
    if not eligible_booking(b,service_date):
        raise ValueError('Breakfast is available each morning after check-in through the verified checkout date.')
    if current and service_date.isoformat()!=business_today():raise ValueError('Breakfast orders require today’s explicitly confirmed service date.')
    return b

def additional_price(db):
    return guest_charge_settings(db)['additional_breakfast_price'].quantize(Decimal('0.01'))

def price_text(value):return format(value.quantize(Decimal('0.01')),'f')

def allowance_for(db,booking_id,service_date):
    return db.query(BreakfastAllowance).filter_by(booking_id=booking_id,service_date=service_date.isoformat()).with_for_update().first()

def state(db,a):
    used=db.query(BreakfastGuestSlot).filter_by(allowance_id=a.id).order_by(BreakfastGuestSlot.guest_slot).all()
    occupied={r.guest_slot for r in used}
    return {'booking_id':a.booking_id,'service_date':a.service_date,'included_count':a.included_count,
            'included_remaining':len(set(range(1,a.included_count+1))-occupied),'used_slots':sorted(occupied),
            'available_included_slots':[slot for slot in range(1,a.included_count+1) if slot not in occupied],
            'additional_price':price_text(additional_price(db)),'confirmed':True}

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
        from app.services.breakfast_plans import plan_rows
        if any(p.status=='planned' for p in plan_rows(db,a)):
            raise EntitlementConflict('Cancel existing breakfast plans before changing the confirmed count.')
        a.included_count=payload.included_count;a.confirmed_by=user
    else:
        a=BreakfastAllowance(booking_id=booking_id,service_date=service_date.isoformat(),included_count=payload.included_count,confirmed_by=user)
        db.add(a)
    db.commit();return state(db,a)

def reservation_view(db,row):
    payload=json.loads(row.request_json)
    a=db.get(BreakfastAllowance,row.allowance_id)
    b=db.get(Booking,a.booking_id)
    # Historical pre-settings reservations used the fixed ₱200 contract. Never reprice them.
    snapshot=Decimal(str(payload.get('additional_price_snapshot',LEGACY_ADDITIONAL_PRICE)))
    lines=[{**c,'base_price':price_text(Decimal('0') if c['charge_kind']=='included' else snapshot)} for c in payload['choices']]
    total=sum((Decimal(c['base_price']) for c in lines),Decimal('0'))
    return {'booking_key':b.external_booking_id or f'accounting:{b.id}','room_name':b.room_name,'reservation_id':row.id,'booking_id':a.booking_id,'service_date':a.service_date,
            'choices':lines,'extras':payload['extras'],'base_total':price_text(total),'additional_price_snapshot':price_text(snapshot),
            'pos_order_uuid':row.pos_order_uuid,'pos_order_no':row.pos_order_no,'state':'linked' if row.pos_order_uuid else 'reserved'}

def request_hash(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def request_data(payload,legacy=False):
    data=payload.model_dump(mode='json',exclude={'expected_additional_price'} if legacy else None)
    for choice in data['choices']:
        for key in ('drink_choice','plan_revision'):
            if choice.get(key) is None:choice.pop(key,None)
    return data

def same_request(row,payload,digest):
    if row.request_digest==digest:return True
    stored=json.loads(row.request_json)
    # A legacy reservation predates the expected-quote field. Only its original fixed price may replay.
    if 'additional_price_snapshot' in stored or payload.expected_additional_price not in (None,LEGACY_ADDITIONAL_PRICE):return False
    legacy=request_data(payload,legacy=True)
    return row.request_digest==request_hash(legacy)

def replay_view(db,row,payload,digest):
    if not same_request(row,payload,digest):raise EntitlementConflict('Breakfast request ID was used with different details.')
    if not row.pos_order_uuid:
        locked_booking(db,payload.booking_id,payload.service_date,current=True)
    return reservation_view(db,row)

def reserve(db,payload):
    data=request_data(payload);digest=request_hash(data)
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
    from app.services.breakfast_plans import enabled,plan_rows
    plans={p.guest_slot:p for p in plan_rows(db,a) if p.status=='planned'}
    for c in payload.choices:
        p=plans.get(c.guest_slot)
        if enabled():
            if not c.drink_choice:raise ValueError('Choose one included drink for every guest.')
            if p and (p.reservation_id or p.revision!=c.plan_revision):raise BreakfastPlanChanged('Breakfast plan changed. Refresh before sending. No reservation was created.')
            if not p and c.plan_revision:raise BreakfastPlanChanged('Breakfast plan changed. Refresh before sending. No reservation was created.')
        elif c.drink_choice or c.plan_revision or p:raise EntitlementConflict('Breakfast planning is not active.')
    snapshot=additional_price(db)
    if any(c.charge_kind=='additional' for c in payload.choices) and payload.expected_additional_price!=snapshot:
        raise BreakfastQuoteChanged(QUOTE_CHANGED)
    # Store server-controlled immutable quote evidence; request digest remains the original client request.
    raw=json.dumps({**data,'additional_price_snapshot':price_text(snapshot)},sort_keys=True,separators=(',',':'),allow_nan=False)
    row=BreakfastReservation(id=payload.client_request_id,allowance_id=a.id,request_digest=digest,request_json=raw,actor_id=payload.actor_id)
    try:
        db.add(row);db.flush()
        db.add_all(BreakfastGuestSlot(allowance_id=a.id,reservation_id=row.id,guest_slot=c.guest_slot,charge_kind=c.charge_kind) for c in payload.choices)
        for c in payload.choices:
            if c.guest_slot in plans:plans[c.guest_slot].reservation_id=row.id
        db.commit()
    except IntegrityError:
        db.rollback();old=db.get(BreakfastReservation,payload.client_request_id)
        if old and same_request(old,payload,digest):return replay_view(db,old,payload,digest)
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
