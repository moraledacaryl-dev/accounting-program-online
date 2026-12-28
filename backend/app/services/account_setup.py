"""Owner-reviewed bookkeeping identity setup. No bank interaction or ledger effects."""
import json,re,unicodedata
from datetime import datetime,timezone
from pydantic import BaseModel,ConfigDict,Field,field_validator
from typing import Literal
from fastapi import HTTPException
from sqlalchemy import select,text
from sqlalchemy.exc import IntegrityError
from app.models.entities import FinancialAccount,AuditEvent
from app.services.audit_service import record_audit
from app.services.auth_service import is_integration_username

# Semantic identities only; no real private account numbers, balances or local user IDs.
IDENTITIES={
    'vault':('Vault',{'safe','cash_drawer'}),'reception_drawer':('Reception Drawer',{'cash_drawer'}),
    'cafe_till':('Café Till',{'cash_drawer'}),'bar_till':('Bar Till',{'cash_drawer'}),
    'chiller':('Chiller',{'cash_drawer'}),'pool_money':('Pool Money',{'cash_drawer'}),
    'owner_gcash':('Owner GCash',{'ewallet'}),'dad_gcash':('Dad GCash',{'ewallet'}),
    'bpi':('BPI',{'bank'}),'metrobank':('Metrobank',{'bank'}),'pnb':('PNB',{'bank'}),
}
DRAFT_ACTION='identity_setup_draft'
REUSE_ACTION='identity_setup_reuse'
LEGACY_ACTION='identity_setup_legacy_hold'
DRAFT_MARKER='[Identity draft: opening not established]'
ACTIONS=(DRAFT_ACTION,REUSE_ACTION,LEGACY_ACTION)

def fail(status,message):
    raise HTTPException(status,message,headers={'Cache-Control':'no-store, private'})

def owner(user):
    if not user.is_active or user.must_change_password or user.role!='owner' or is_integration_username(user.username):
        fail(403,'Owner setup access only.')

def normalized(value):
    return ''.join(c for c in unicodedata.normalize('NFKD',value).casefold() if c.isalnum())

def clean_text(value,length):
    value=value.strip()
    if not value or len(value)>length or not value.isprintable() or re.search(r'\d{5,}',value):
        raise ValueError('Use a short label or masked reference only. Do not enter full account numbers.')
    return value

class DraftInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    key:str
    name:str=Field(min_length=1,max_length=100)
    code:str=Field(min_length=1,max_length=60)
    account_type:Literal['cash_drawer','safe','bank','ewallet']
    reason:str=Field(min_length=1,max_length=400)
    distinct_verified:Literal[True]
    @field_validator('name','reason')
    @classmethod
    def safe_text(cls,v):return clean_text(v,400)
    @field_validator('code')
    @classmethod
    def code_text(cls,v):
        v=v.strip().upper()
        if not re.fullmatch(r'[A-Z][A-Z0-9-]{2,59}',v) or re.search(r'\d{5,}',v):raise ValueError('Use a unique short internal code.')
        return v

class ReviewInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    decision:Literal['reuse','legacy_hold']
    account_id:int=Field(gt=0)
    key:str|None=None
    reason:str=Field(min_length=1,max_length=400)
    verified:Literal[True]
    @field_validator('reason')
    @classmethod
    def reason_text(cls,v):return clean_text(v,400)

def lock_registry(db):
    # Serialize all owner setup actions, including normalized-name and
    # logical identity checks, on the existing PostgreSQL transaction.
    # Code uniqueness is additionally enforced by the account table.
    if db.get_bind().dialect.name=='postgresql':
        db.execute(text('SELECT pg_advisory_xact_lock(5824292328104721)'))

def decisions(db):
    rows=db.execute(select(AuditEvent).where(AuditEvent.entity_type=='financial_account',AuditEvent.action.in_(ACTIONS)).order_by(AuditEvent.id)).scalars().all()
    entries={}
    used={}
    for event in rows:
        try:
            detail=json.loads(event.after_json)
            key=detail.get('identity_key')
            if event.entity_id in entries:raise ValueError()
            if event.action in {DRAFT_ACTION,REUSE_ACTION}:
                if key not in IDENTITIES or key in used:raise ValueError()
                used[key]=event.entity_id
            elif key is not None:raise ValueError()
            entries[event.entity_id]=(event,detail)
        except (ValueError,TypeError,AttributeError):
            fail(503,'Setup review history requires owner inspection.')
    return entries,used

def is_setup_draft(db,account_id):
    return db.execute(select(AuditEvent.id).where(AuditEvent.entity_type=='financial_account',AuditEvent.entity_id==account_id,AuditEvent.action==DRAFT_ACTION).limit(1)).scalar_one_or_none() is not None

def projection(row,entry=None):
    event,detail=entry if entry else (None,{})
    action=event.action if event else None
    return {'id':row.id,'name':row.name,'code':row.code,'type':row.account_type,'currency':row.currency,'active':bool(row.is_active),
        'physical_count':bool(row.requires_physical_count),'reconciliation':row.reconciliation_mode,
        'decision':('Draft — opening not established' if action==DRAFT_ACTION else 'Reuse reviewed' if action==REUSE_ACTION else 'Legacy hold' if action==LEGACY_ACTION else 'Not reviewed'),
        'identity_key':detail.get('identity_key'),'reviewed_at':detail.get('reviewed_at'),
        'reviewed_by':event.username if event else None}

def view(db,user):
    owner(user)
    entries,used=decisions(db)
    rows=db.execute(select(FinancialAccount).order_by(FinancialAccount.code)).scalars().all()
    return {'identities':[{'key':k,'label':v[0],'types':sorted(v[1]),'assigned':k in used} for k,v in IDENTITIES.items()],
        'accounts':[projection(row,entries.get(row.id)) for row in rows]}
def audit(db,user,row,action,key,reason):
    data={'identity_key':key,'name':row.name,'code':row.code,'type':row.account_type,
          'reason':reason,'reviewed_at':datetime.now(timezone.utc).isoformat(timespec='seconds'),
          'opening_status':'unestablished' if action==DRAFT_ACTION else 'unchanged'}
    event=record_audit(db,entity_type='financial_account',entity_id=row.id,action=action,user=user,after=data)
    db.flush()
    return projection(row,(event,data))

def validate_identity(key,account_type,used):
    if key not in IDENTITIES or account_type not in IDENTITIES[key][1]:
        fail(422,'Choose the intended identity and compatible account type.')
    if key in used:fail(409,'This bookkeeping identity already has a reviewed account.')

def create_draft(db,user,payload):
    owner(user);lock_registry(db)
    entries,used=decisions(db)
    validate_identity(payload.key,payload.account_type,used)
    label=normalized(payload.name)
    if not label:fail(422,'Enter a unique account label.')
    # No automatic bootstrap, code generator, integration, balance mutation,
    # or financial transaction. Inspect every active and inactive identity.
    existing=db.execute(select(FinancialAccount).order_by(FinancialAccount.id).with_for_update()).scalars().all()
    if any(normalized(x.name)==label or normalized(x.code)==normalized(payload.code) or normalized(x.name)==normalized(payload.code) or normalized(x.code)==label for x in existing):
        fail(409,'This account label or code already exists. Review the existing account instead.')
    row=FinancialAccount(name=payload.name,code=payload.code,account_type=payload.account_type,currency='PHP',
        is_active=False,requires_daily_reconciliation=False,reconciliation_mode='none',requires_physical_count=False,
        approval_required_on_variance=True,variance_tolerance=0,opening_balance=0,current_balance=0,
        notes=DRAFT_MARKER+' Storage placeholder only; no opening observation or ledger movement.')
    try:
        db.add(row);db.flush()
        result=audit(db,user,row,DRAFT_ACTION,payload.key,payload.reason)
        db.commit();return result
    except IntegrityError:
        db.rollback();fail(409,'Account identity already exists. Refresh and review.')

def review_existing(db,user,payload):
    owner(user);lock_registry(db)
    entries,used=decisions(db)
    row=db.execute(select(FinancialAccount).where(FinancialAccount.id==payload.account_id).with_for_update()).scalar_one_or_none()
    if not row:fail(404,'Account not found.')
    if row.id in entries or (row.notes or '').startswith(DRAFT_MARKER):
        fail(409,'Account identity already has a reviewed setup decision.')
    if payload.decision=='reuse':
        if not row.is_active or row.currency!='PHP':fail(422,'Review only an active PHP account for reuse.')
        validate_identity(payload.key,row.account_type,used)
        action=REUSE_ACTION
    else:
        if payload.key is not None:fail(422,'Legacy hold cannot claim an active identity.')
        action=LEGACY_ACTION
    result=audit(db,user,row,action,payload.key,payload.reason)
    db.commit();return result
