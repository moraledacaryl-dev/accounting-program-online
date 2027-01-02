"""Scoped, immutable physical counts. No cash movement or reconciliation posting."""
import json,os,re
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from uuid import UUID
from pydantic import BaseModel,ConfigDict,Field,field_validator,model_validator
from sqlalchemy import select,or_
from sqlalchemy.exc import IntegrityError
from app.models.cash_custody import CashCustodyObservation as Observation
from app.core.business_clock import BUSINESS_TIMEZONE,business_today
from app.schemas.cashflow import PHP_DENOMINATIONS, PieceCount
from app.services import daily_cash_lane as shared

def scope():
    if os.getenv('ACCOUNTING_CASH_CUSTODY_ENABLED')!='true':
        shared.fail(404,'Cash counts are unavailable.')
    try:
        raw=os.getenv('ACCOUNTING_CASH_CUSTODY_SCOPE_JSON','')
        if not 0<len(raw)<=24000: raise ValueError()
        data=json.loads(raw,object_pairs_hook=shared.pairs)
        if set(data)!={'accounts','staff','reviewers'} or not all(isinstance(v,dict) and v for v in data.values()): raise ValueError()
        ids=set();codes=set();staff_ids=set();names=set()
        for key,item in data['accounts'].items():
            if key not in shared.ACCOUNTS or set(item)!={'id','code','type'} or item['type'] not in {'cash_drawer','petty_cash','safe'}: raise ValueError()
            ident=shared.positive_id(item['id']);code=shared.checked_text(item['code'],80)
            if ident in ids or code in codes: raise ValueError()
            ids.add(ident);codes.add(code)
        for uid,item in data['staff'].items():
            if not re.fullmatch(r'[1-9][0-9]{0,9}',uid) or int(uid)>2147483647 or set(item)!={'username','staff_id','department','accounts'}: raise ValueError()
            name=shared.checked_text(item['username'],100);sid=shared.checked_text(item['staff_id'],120)
            shared.checked_text(item['department'],120)
            if name in names or sid in staff_ids: raise ValueError()
            names.add(name);staff_ids.add(sid)
            accounts=item['accounts']
            if not isinstance(accounts,list) or not accounts or len(accounts)!=len(set(accounts)) or not set(accounts)<=set(data['accounts']): raise ValueError()
        for uid,name in data['reviewers'].items():
            if not re.fullmatch(r'[1-9][0-9]{0,9}',uid) or int(uid)>2147483647 or uid in data['staff'] or shared.checked_text(name,100) in names: raise ValueError()
            names.add(name)
        return data
    except (ValueError,TypeError,KeyError,AttributeError):
        shared.fail(503,'Cash count setup is not verified.')

class Actual(BaseModel):
    model_config=ConfigDict(extra='forbid')
    business_date:str
    amount:Decimal=Field(ge=0,le=Decimal('9999999.99'),decimal_places=2)
    note:str=Field(min_length=1,max_length=400)
    denomination_counts:dict[str,PieceCount]|None=None
    @model_validator(mode='after')
    def validate_denomination_total(self):
        counts=self.denomination_counts
        if counts is None:return self
        if not counts or set(counts)-PHP_DENOMINATIONS.keys():
            raise ValueError('Enter known denomination counts.')
        total=sum(PHP_DENOMINATIONS[k][0]*n for k,n in counts.items())
        if Decimal(total)/100!=self.amount:
            raise ValueError('Counted amount must equal the denomination total.')
        return self
    @field_validator('note')
    @classmethod
    def note_text(cls,v):
        v=v.strip()
        if not v or not v.isprintable(): raise ValueError('Enter a short note.')
        return v
class Opening(Actual):
    account:str
    request_key:UUID
class ReviewSnapshot(BaseModel):
    model_config=ConfigDict(extra='forbid')
    account:str
    business_date:str
    closing_business_date:str
    closed_at:str
    review_date:str

class Review(BaseModel):
    model_config=ConfigDict(extra='forbid')
    snapshot:ReviewSnapshot|None=None
    decision:str
    opening:Decimal|None=Field(default=None,ge=0,le=Decimal('9999999.99'),decimal_places=2)
    closing:Decimal|None=Field(default=None,ge=0,le=Decimal('9999999.99'),decimal_places=2)
    reason:str=Field(min_length=1,max_length=400)

def now():return datetime.now(timezone.utc)
def stamp(dt):return dt.isoformat(timespec='seconds')
def status(r):return 'Open' if r.closed_at is None else ('Verified' if r.review_decision=='verified' else 'Needs review' if r.review_decision=='held' else 'Awaiting owner review')
def project(r,owner=False):
    result={'id':r.id,'account':r.account_key,'label':shared.ACCOUNTS[r.account_key],'business_date':r.business_date,
        'opening':format(r.opening_amount,'.2f'),'opened_at':r.opened_at,'closing':format(r.closing_amount,'.2f') if r.closing_amount is not None else None,
        'opening_denominations':r.opening_denominations,'closing_denominations':r.closing_denominations,
        'closed_at':r.closed_at,'closing_business_date':r.closing_business_date,'closing_note':r.closing_note,'status':status(r)}
    if owner:
        result.update(actor=r.actor_username,staff_id=r.staff_id,opening_note=r.opening_note,reviewed_at=r.reviewed_at,
            reviewer=r.reviewer_username,review_reason=r.review_reason)
    return result

def assigned(db,config,user,key,lock=False):
    grant=shared.actor(db,config,user)
    if key not in grant['accounts']: shared.fail(403,'Cash box is not assigned.')
    account=shared.account(db,config,key,lock=lock)
    return grant,account

def verify_snapshot(r,account,key):
    if (r.account_id,r.account_key,r.account_code)!=(account.id,key,account.code):
        shared.fail(409,'Cash box mapping changed. Ask the owner.')

def today(db,config,user):
    day=business_today()
    if user.role=='owner':
        shared.reviewer(config,user)
        # Reviews are stamped in UTC. Use Manila midnight boundaries even when
        # the opening and the closing both belong to earlier business days.
        midnight=datetime.fromisoformat(day).replace(tzinfo=BUSINESS_TIMEZONE)
        start=stamp(midnight.astimezone(timezone.utc))
        end=stamp((midnight+timedelta(days=1)).astimezone(timezone.utc))
        reviewed_today=(Observation.reviewed_at>=start) & (Observation.reviewed_at<end)
        pending=Observation.review_decision.is_(None)
        rows=db.execute(select(Observation).where(or_(
            pending,Observation.review_decision=='held',reviewed_today,
            Observation.business_date==day,Observation.closing_business_date==day,
        )).order_by(pending.desc(),Observation.reviewed_at.desc(),Observation.id.desc()).limit(301)).scalars().all()
        return {'mode':'owner','business_date':day,'entries':[project(r,True) for r in rows[:300]],
                'has_more':len(rows)>300}
    grant=shared.actor(db,config,user)
    boxes=[]
    for key in grant['accounts']:
        _,account=assigned(db,config,user,key)
        current=db.execute(select(Observation).where(Observation.active_account_id==account.id)).scalar_one_or_none()
        own=bool(current and (current.actor_id,current.actor_username,current.staff_id)==(user.id,user.username,grant['staff_id']))
        if own:verify_snapshot(current,account,key)
        boxes.append({'key':key,'label':shared.ACCOUNTS[key],'state':'Open' if own else 'In use' if current else 'Ready','observation':project(current) if own else None})
    rows=db.execute(select(Observation).where(Observation.actor_id==user.id,Observation.actor_username==user.username,Observation.staff_id==grant['staff_id'],
        or_(Observation.business_date==day,Observation.closing_business_date==day)).order_by(Observation.id.desc()).limit(100)).scalars().all()
    return {'mode':'staff','business_date':day,'boxes':boxes,'entries':[project(r) for r in rows if r.account_key in grant['accounts']]}

def open_box(db,config,user,payload):
    grant,account=assigned(db,config,user,payload.account,lock=True)
    if payload.denomination_counts is not None and account.currency!='PHP':shared.fail(422,'Philippine denominations require a PHP cash box.')
    captured=now();day=business_today(captured)
    old=db.execute(select(Observation).where(Observation.actor_id==user.id,Observation.request_key==str(payload.request_key))).scalar_one_or_none()
    if old:
        verify_snapshot(old,account,payload.account)
        if (old.actor_username,old.staff_id,old.business_date,old.opening_amount,old.opening_note,old.opening_denominations)!=(user.username,grant['staff_id'],payload.business_date,payload.amount,payload.note,payload.denomination_counts):shared.fail(409,'Count request changed.')
        return project(old)
    if payload.business_date!=day: shared.fail(409,'Business date changed. Refresh.')
    if db.execute(select(Observation.id).where(Observation.active_account_id==account.id)).scalar_one_or_none() is not None:
        shared.fail(409,'Cash box is already open. Complete its closing count first.')
    row=Observation(account_id=account.id,account_key=payload.account,account_code=account.code,active_account_id=account.id,
        actor_id=user.id,actor_username=user.username,staff_id=grant['staff_id'],request_key=str(payload.request_key),
        business_date=day,opening_amount=payload.amount,opening_note=payload.note,opening_denominations=payload.denomination_counts,opened_at=stamp(captured))
    try:
        db.add(row);db.flush();result=project(row);db.commit();return result
    except IntegrityError:
        db.rollback();shared.fail(409,'Cash box count already exists. Refresh before retrying.')

def close_box(db,config,user,ident,payload):
    grant=shared.actor(db,config,user)
    row=db.execute(select(Observation).where(Observation.id==ident,Observation.actor_id==user.id).with_for_update().execution_options(populate_existing=True)).scalar_one_or_none()
    if not row or (row.actor_username,row.staff_id)!=(user.username,grant['staff_id']):shared.fail(404,'Count not found.')
    _,account=assigned(db,config,user,row.account_key,lock=True);verify_snapshot(row,account,row.account_key)
    if payload.denomination_counts is not None and account.currency!='PHP':shared.fail(422,'Philippine denominations require a PHP cash box.')
    if row.closed_at:
        if (row.closing_amount,row.closing_note,row.closing_business_date,row.closing_denominations)==(payload.amount,payload.note,payload.business_date,payload.denomination_counts):return project(row)
        shared.fail(409,'Closing count is already recorded.')
    captured=now();day=business_today(captured)
    if payload.business_date!=day:shared.fail(409,'Business date changed. Refresh.')
    row.closing_amount=payload.amount;row.closing_note=payload.note;row.closing_denominations=payload.denomination_counts;row.closed_at=stamp(captured);row.closing_business_date=day;row.active_account_id=None
    result=project(row);db.commit();return result

def verify_closed_count(row,account,captured):
    """Recheck persisted physical proof, not just the amounts on screen."""
    try:
        opening=Actual(business_date=row.business_date,amount=row.opening_amount,
            note=row.opening_note,denomination_counts=row.opening_denominations)
        closing=Actual(business_date=row.closing_business_date,amount=row.closing_amount,
            note=row.closing_note,denomination_counts=row.closing_denominations)
        opened=datetime.fromisoformat(row.opened_at)
        closed=datetime.fromisoformat(row.closed_at)
        if (opened.utcoffset() is None or closed.utcoffset() is None or captured.utcoffset() is None
                or not opened<=closed<=captured
                or business_today(opened)!=row.business_date or business_today(closed)!=row.closing_business_date
                or row.active_account_id is not None
                or (account.currency!='PHP' and (opening.denomination_counts is not None or closing.denomination_counts is not None))):
            raise ValueError()
    except (ValueError,TypeError,OverflowError,AttributeError):
        shared.fail(409,'Stored physical count or denomination evidence requires review. Mark held; do not verify.')


def review(db,config,user,ident,payload):
    shared.reviewer(config,user)
    row=db.execute(select(Observation).where(Observation.id==ident).with_for_update().execution_options(populate_existing=True)).scalar_one_or_none()
    if not row:shared.fail(404,'Count not found.')
    if row.actor_id==user.id or row.actor_username==user.username:shared.fail(403,'Independent owner review is required.')
    if not row.closed_at or row.review_decision:shared.fail(409,'Only unreviewed closed counts can be reviewed.')
    account=shared.account(db,config,row.account_key,lock=True);verify_snapshot(row,account,row.account_key)
    captured=now()
    # The closed observation is immutable. Its close timestamp identifies the
    # version the owner saw. Legacy callers still have the original proof checks.
    expected=payload.snapshot
    if expected and (expected.account,expected.business_date,expected.closing_business_date,expected.closed_at,expected.review_date)!=(
            row.account_key,row.business_date,row.closing_business_date,row.closed_at,business_today(captured)):
        shared.fail(409,'Count details or review date changed. Refresh before reviewing.')
    note=payload.reason.strip()
    if payload.decision not in {'verified','held'} or not note or not note.isprintable():shared.fail(422,'Enter an independent review reason.')
    if payload.decision=='verified':
        if (payload.opening,payload.closing)!=(row.opening_amount,row.closing_amount):shared.fail(422,'Independently check both counts before verification.')
        verify_closed_count(row,account,captured)
    row.reviewer_id=user.id;row.reviewer_username=user.username;row.reviewed_at=stamp(captured);row.review_decision=payload.decision;row.review_reason=note
    result=project(row,True);db.commit();return result
