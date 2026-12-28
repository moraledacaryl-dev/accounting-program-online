"""Owner-only isolated historical source review. No ledger mutations or accounting approval."""
from datetime import datetime,timezone
from decimal import Decimal
import hashlib,json,re
from typing import Literal
from urllib.parse import urlsplit
from pydantic import BaseModel,ConfigDict,Field,field_validator
from sqlalchemy import select,text,func
from sqlalchemy.exc import IntegrityError
from app.models.historical_cash_evidence import HistoricalCashEvidence as Evidence
from app.services.account_setup import owner,fail

def now():return datetime.now(timezone.utc).isoformat(timespec='seconds')

class Source(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    source_ref:str=Field(min_length=3,max_length=120,pattern=r'^[A-Z0-9][A-Z0-9_.:-]+$')
    source_date:str=Field(min_length=1,max_length=100)
    kind:Literal['expense_candidate','transfer_candidate','receipt_candidate','cash_advance_candidate','refund_candidate','noncash_discount','other_hold']
    amount:Decimal|None=Field(default=None,ge=0,max_digits=16,decimal_places=2)
    source_account:str=Field(default='',max_length=200)
    destination:str=Field(default='',max_length=200)
    source_category:str=Field(default='',max_length=200)
    source_note:str=Field(default='',max_length=2000)
    hold_reason:str=Field(min_length=1,max_length=2000)
    source_link:str=Field(min_length=1,max_length=700)
    other_source_link:str=Field(default='',max_length=700)
    @field_validator('source_link','other_source_link')
    @classmethod
    def source_url(cls,value):
        if not value:return value
        try:
            url=urlsplit(value)
            if url.scheme!='https' or url.hostname not in {'docs.google.com','drive.google.com'} or url.username or url.password or url.port is not None:
                raise ValueError()
        except (ValueError,TypeError):
            raise ValueError('Use an HTTPS Google Drive source link.')
        return value

class Batch(BaseModel):
    model_config=ConfigDict(extra='forbid')
    rows:list[Source]=Field(min_length=1,max_length=100)

class Review(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    decision:Literal['evidence_checked','held','excluded_duplicate']
    reason:str=Field(min_length=1,max_length=1000)
    content_hash:str=Field(pattern=r'^[a-f0-9]{64}$')

def encode(source):
    raw=source.model_dump(mode='json')
    if source.amount is not None:raw['amount']=str(source.amount.quantize(Decimal('0.01')))
    canonical=json.dumps(raw,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    return canonical,hashlib.sha256(canonical.encode('utf-8')).hexdigest()

def project(row):
    return {'id':row.id,'source':json.loads(row.source_json),'content_hash':row.content_hash,
            'created_at':row.created_at,'created_by':row.actor_name,'review_decision':row.review_decision,
            'review_reason':row.review_reason,'reviewed_at':row.reviewed_at,'reviewed_by':row.reviewer_name,
            'ledger_state':'not_posted'}

def registry_lock(db):
    if db.get_bind().dialect.name=='postgresql':
        db.execute(text('SELECT pg_advisory_xact_lock(5824292328104728)'))

def stage(db,user,payload):
    owner(user)
    encoded={}
    for source in payload.rows:
        raw,digest=encode(source)
        if source.source_ref in encoded and encoded[source.source_ref][1]!=digest:
            fail(409,'Conflicting duplicate source reference within batch; nothing saved.')
        encoded[source.source_ref]=(raw,digest)
    registry_lock(db)
    existing={row.source_ref:row for row in db.execute(select(Evidence).where(Evidence.source_ref.in_(list(encoded))).with_for_update()).scalars()}
    for ref,(raw,digest) in encoded.items():
        if ref in existing and existing[ref].content_hash!=digest:
            fail(409,'A source reference already exists with different evidence; nothing saved.')
    created=0
    for ref,(raw,digest) in encoded.items():
        if ref in existing:continue
        db.add(Evidence(source_ref=ref,content_hash=digest,source_json=raw,created_by=user.id,actor_name=user.username,created_at=now()))
        created+=1
    try:db.commit()
    except IntegrityError:
        db.rollback();fail(409,'Concurrent source import; retry the exact batch.')
    return {'created':created,'already_staged':len(encoded)-created,'ledger_state':'not_posted'}

def listing(db,user,offset,limit):
    owner(user)
    total=db.execute(select(func.count()).select_from(Evidence)).scalar_one()
    data=db.execute(select(Evidence).order_by(Evidence.id).offset(offset).limit(limit)).scalars().all()
    return {'rows':[project(r) for r in data],'total':total,'ledger_state':'not_posted'}

def review(db,user,id,payload):
    owner(user)
    row=db.execute(select(Evidence).where(Evidence.id==id).with_for_update()).scalar_one_or_none()
    if not row:fail(404,'Source evidence not found.')
    if row.content_hash!=payload.content_hash:fail(409,'Source changed; reload owner review.')
    if row.review_decision is not None:
        if row.review_decision==payload.decision and row.review_reason==payload.reason:return project(row)
        fail(409,'The immutable review already exists; retain it as evidence.')
    row.review_decision=payload.decision;row.review_reason=payload.reason;row.reviewed_by=user.id
    row.reviewer_name=user.username;row.reviewed_at=now();db.commit();db.refresh(row)
    return project(row)
