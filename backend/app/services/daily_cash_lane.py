"""Default-off, scoped manual Daily Cash Management intake.

Use canonical pending MoneyTransaction rows; never post on staff submission.
Only verified, non-integrated cash categories are allowed. The other sheet
categories retain their authoritative workflows and never become duplicate cash.
"""
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError

from app.core.business_clock import business_today
from app.models.entities import AccountTransfer, ExternalEmployeeReference, FinancialAccount, MoneyTransaction, TaxonomyNode
from app.models.reception_payment import ReceptionPaymentObservation
from app.schemas.cashflow import CashflowActionPayload, MoneyTransactionCreate
from app.services import pool_tariff
from app.services.auth_service import is_integration_username
from app.services.bir_service import ensure_date_unlocked
from app.services.cashflow_service import create_money_transaction, _ensure_cash_day_open
from app.services.money_transaction_mutation_service import approve_money_transaction, cancel_money_transaction

SOURCE = 'daily_cash_staff'
STAFF_SOURCE = 'hidden_oasis_staff_payroll'
ACCOUNTS = {
    'cafe_till': 'Café Till', 'bar_till': 'Bar Till', 'reception_drawer': 'Reception Drawer',
    'pool_money': 'Pool Money', 'vault': 'Vault', 'chiller': 'Chiller',
}
# Sheet labels are not GL codes. Exact active taxonomy mapping is separately
# configured per allowed manual category; no generic cash category fallback.
CATEGORY = {
    'pool_sales': ('Intake', 'Sales (Pool)', 'manual'),
    'donations': ('Intake', 'Donations', 'manual'),
    'other_income': ('Intake', 'Other Income', 'manual'),
    'ice_cream_sales': ('Intake', 'Sales (Ice Cream)', 'manual'),
    'chiller_sales': ('Intake', 'Sales (Chiller)', 'POS'),
    'cafe_sales': ('Intake', 'Sales (Cafe)', 'POS'),
    'bar_sales': ('Intake', 'Sales (Bar)', 'POS'),
    'room_sales': ('Intake', 'Room Sales', 'Beds24 / booking collection'),
    'ingredients_supplies': ('Expense', 'Ingredients & Supplies', 'Inventory / supplier settlement'),
    'utilities': ('Expense', 'Utilities', 'manual'),
    'repairs': ('Expense', 'Repairs & Maintenance', 'manual'),
    'marketing': ('Expense', 'Marketing', 'manual'),
    'bank_fees': ('Expense', 'Bank & Professional Fees', 'owner / bank reconciliation'),
    'equipment_furniture': ('Expense', 'Equipment & Furniture', 'Assets / procurement'),
    'renovation': ('Expense', 'Renovation / Expansion', 'owner / project costs'),
    'refunds': ('Expense', 'Refunds', 'original transaction reversal'),
    'licences_taxes': ('Expense', 'Licenses, Permits & Taxes', 'owner / statutory'),
    'transportation': ('Expense', 'Transportation', 'manual'),
    'miscellaneous': ('Expense', 'Miscellaneous', 'manual'),
    'cash_advance': ('Expense', 'Cash Advance', 'authorized staff advance'),
    'vault_bank': ('Transfer', 'Vault to Bank', 'canonical account transfer'),
    'bank_vault': ('Transfer', 'Bank to Vault', 'canonical account transfer'),
    'cash_till': ('Transfer', 'Cash to Till', 'canonical account transfer'),
    'till_cash': ('Transfer', 'Till to Cash', 'canonical account transfer'),
    'cash_vault': ('Transfer', 'Cash to Vault', 'canonical account transfer'),
    'reconcile': ('Adjustment', 'Reconcile', 'independent cash reconciliation'),
}
EXTERNAL_MODULES = {'inventory', 'procurement', 'restaurant', 'breakfast', 'cafe', 'bar', 'rooms', 'payroll', 'channel', 'ota'}
def fail(status=503, message='Daily cash workflow is not configured.'):
    raise HTTPException(status, message, headers={'Cache-Control': 'no-store, private'})

def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate configuration key')
        result[key] = value
    return result

def positive_id(value):
    if type(value) is not int or not 1 <= value <= 2147483647:
        raise ValueError('invalid id')
    return value

def checked_text(value, length=200):
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > length or not value.isprintable():
        raise ValueError('invalid text')
    return value

def config():
    if os.getenv('ACCOUNTING_DAILY_CASH_ENTRY_ENABLED') != 'true':
        fail(404, 'Daily cash entry is unavailable.')
    try:
        raw = os.getenv('ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON', '')
        if not 1 <= len(raw) <= 24000:
            raise ValueError('invalid scope')
        data = json.loads(raw, object_pairs_hook=pairs)
        if set(data) != {'accounts', 'categories', 'staff', 'reviewers'}:
            raise ValueError('invalid scope')
        accounts, categories, staff, reviewers = (data[k] for k in ('accounts','categories','staff','reviewers'))
        if not all(isinstance(v, dict) and v for v in (accounts,categories,staff,reviewers)):
            raise ValueError('empty scope')
        if not set(accounts) <= set(ACCOUNTS) or len(staff)>30 or len(reviewers)>10 or set(staff)&set(reviewers):
            raise ValueError('invalid scope')
        account_ids, account_codes, employee_ids, usernames = set(), set(), set(), set()
        for key, value in accounts.items():
            if set(value) != {'id','code','type'} or value['type'] not in {'cash_drawer','petty_cash','safe'}:
                raise ValueError('invalid cash account')
            account_id, code = positive_id(value['id']), checked_text(value['code'],80)
            if account_id in account_ids or code in account_codes:
                raise ValueError('cash accounts must be separate')
            account_ids.add(account_id); account_codes.add(code)
        taxonomy_ids = set()
        for key, value in categories.items():
            if key not in CATEGORY or CATEGORY[key][2]!='manual' or set(value)!={'id','module','category','bucket','item'}:
                raise ValueError('not an approved manual category')
            if positive_id(value['id']) in taxonomy_ids:
                raise ValueError('category mapping must be unique')
            taxonomy_ids.add(value['id'])
            for field in ('module','category','bucket','item'):
                checked_text(value[field])
            if value['module'] in EXTERNAL_MODULES:
                raise ValueError('external source owns category')
        for key, value in staff.items():
            if not re.fullmatch(r'[1-9][0-9]{0,9}',key) or int(key)>2147483647 or set(value)!={'username','staff_id','department','accounts'}:
                raise ValueError('invalid staff mapping')
            username=checked_text(value['username'],100)
            sid=checked_text(value['staff_id'],120)
            checked_text(value['department'],120)
            if sid in employee_ids or username in usernames:
                raise ValueError('duplicate staff mapping')
            usernames.add(username); employee_ids.add(sid)
            if not isinstance(value['accounts'],dict) or not value['accounts'] or not set(value['accounts']) <= set(accounts):
                raise ValueError('missing custody assignment')
            for account, keys in value['accounts'].items():
                if not isinstance(keys,list) or not keys or len(keys)!=len(set(keys)) or not set(keys)<=set(categories):
                    raise ValueError('invalid category assignment')
                if 'pool_sales' in keys and account!='pool_money':
                    raise ValueError('pool money must use its own verified cash account')
        for key, username in reviewers.items():
            if not re.fullmatch(r'[1-9][0-9]{0,9}',key) or int(key)>2147483647 or checked_text(username,100) in usernames:
                raise ValueError('reviewer must be independent')
            usernames.add(username)
        return data
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        fail()

def actor(db, scope, user):
    if not user.is_active or user.must_change_password or is_integration_username(user.username):
        fail(403,'Daily cash access is restricted.')
    grant=scope['staff'].get(str(user.id))
    if not grant or grant['username']!=user.username or user.role in {'owner','admin'}:
        fail(403,'Daily cash access is restricted.')
    refs=db.execute(select(ExternalEmployeeReference).where(
        ExternalEmployeeReference.external_source==STAFF_SOURCE,
        ExternalEmployeeReference.source_staff_id==grant['staff_id'],
        ExternalEmployeeReference.active.is_(True),
    )).scalars().all()
    if len(refs)!=1:
        fail(403,'Staff identity is not verified.')
    departments=[v.strip().casefold() for v in (refs[0].department,refs[0].primary_department) if v and v.strip()]
    if not departments or grant['department'].casefold() not in departments:
        fail(403,'Staff department is not verified.')
    return grant

def reviewer(scope,user):
    if (not user.is_active or user.must_change_password or user.role!='owner' or is_integration_username(user.username)
            or scope['reviewers'].get(str(user.id))!=user.username):
        fail(403,'Owner review access is restricted.')

def account(db,scope,key,lock=False):
    entry=scope['accounts'].get(key)
    if not entry:
        fail()
    stmt=select(FinancialAccount).where(FinancialAccount.id==entry['id'])
    if lock:
        stmt=stmt.with_for_update().execution_options(populate_existing=True)
    row=db.execute(stmt).scalar_one_or_none()
    if (not row or (row.code,row.account_type,row.currency)!=(entry['code'],entry['type'],'PHP')
            or not row.is_active or not row.requires_daily_reconciliation or not row.requires_physical_count):
        fail(503,'Cash account identity or custody is not verified.')
    return row

def category(db,scope,key):
    entry=scope['categories'].get(key)
    if not entry:
        fail()
    row=db.get(TaxonomyNode,entry['id'])
    if not row or not row.is_active or (row.module_slug,row.category,row.bucket,row.item)!=tuple(entry[k] for k in ('module','category','bucket','item')):
        fail(503,'Accounting category mapping is not verified.')
    return entry

class EntryInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    business_date: str
    account: str
    category: str
    amount: Decimal = Field(gt=0,le=Decimal('9999999.99'),decimal_places=2)
    receipt_no: str=Field(min_length=1,max_length=120)
    note: str=Field(min_length=1,max_length=400)
    pool_adults: int|None=Field(default=None,ge=0,le=1000,strict=True)
    pool_children: int|None=Field(default=None,ge=0,le=1000,strict=True)

    tariff_revision: int|None=Field(default=None,strict=True,gt=0)
    tariff_exception: Literal['discount','exception']|None=None

    @field_validator('receipt_no')
    @classmethod
    def receipt_number(cls,value):
        value=value.strip().upper()
        if not re.fullmatch(r'[A-Z0-9][A-Z0-9 ._/-]{0,119}',value):
            raise ValueError('Enter the receipt or voucher number.')
        return value

    @field_validator('note')
    @classmethod
    def note_text(cls,value):
        value=value.strip()
        if not value or not value.isprintable():
            raise ValueError('Enter a short, printable payment note.')
        return value

class ReviewInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    decision: str
    receipt_no: str|None=Field(default=None,max_length=120)
    amount: Decimal|None=Field(default=None,gt=0,le=Decimal('9999999.99'),decimal_places=2)
    reason: str=Field(min_length=1,max_length=400)
    pool_adults: int|None=Field(default=None,ge=0,le=1000,strict=True)
    pool_children: int|None=Field(default=None,ge=0,le=1000,strict=True)

def marker(payload,grant,user,tariff=None):
    meta={'actor':user.id,'staff':grant['staff_id'],'account':payload.account,'category':payload.category,'note':payload.note,'pool_adults':payload.pool_adults,'pool_children':payload.pool_children}
    if tariff:
        meta['pool_tariff']=tariff
    return json.dumps(meta,ensure_ascii=True,separators=(',',':'),sort_keys=True)

def row_meta(row):
    # Approval appends its audit on the next line. Never reprice legacy rows.
    try:
        data=json.loads((row.notes or '').splitlines()[0])
        fields={'actor','staff','account','category','note','pool_adults','pool_children'}
        if set(data) not in (fields, fields | {'pool_tariff'}):
            raise ValueError()
        if data['account'] not in ACCOUNTS or data['category'] not in CATEGORY:
            raise ValueError()
        if 'pool_tariff' in data:
            pool_tariff.check_snapshot(row,data)
        return data
    except (ValueError,TypeError,AttributeError,KeyError,IndexError,HTTPException):
        fail(503,'Stored cash evidence requires review.')

def ice_cream_review_snapshot(row):
    """Bind a new independent Ice Cream review to its original checked receipt.

    Only guard the original approved ledger evidence. This is not a separate
    receipt register, signature or authorization to certify a complete day.
    """
    receipt = row.reference_no
    cents = Decimal(str(row.amount)) * 100
    if (not isinstance(receipt, str) or not receipt
            or row.external_id != hashlib.sha256(receipt.encode()).hexdigest()
            or not cents.is_finite() or cents <= 0 or cents != cents.to_integral_value()):
        raise ValueError('Original Ice Cream receipt amount or identity unavailable.')
    return {
        'version': 1, 'transaction_id': row.id, 'business_date': row.transaction_date,
        'captured_at': row.transaction_at, 'account_id': row.financial_account_id,
        'receipt_sha256': row.external_id, 'amount_centavos': int(cents),
        'mapping': [row.module, row.category, row.subcategory, row.level3_item],
        'submission_sha256': hashlib.sha256(row.notes.splitlines()[0].encode()).hexdigest(),
    }


def prior_review(row):
    # Canonical approval/cancellation appends the reason; later reversal
    # appends its own line. The original UTC reviewer evidence stays intact.
    for line in (row.notes or '').splitlines()[1:]:
        for prefix in ('Approved: Daily cash review ', 'Cancelled: Daily cash review '):
            if line.startswith(prefix):
                try:
                    info=json.loads(line[len(prefix):])
                    stamp=datetime.fromisoformat(info['reviewed_at'])
                    if stamp.tzinfo is None or not info.get('reviewer'):
                        continue
                    return info
                except (ValueError,TypeError,KeyError,AttributeError):
                    continue
    return None

def project(row,owner=False):
    meta=row_meta(row)
    review=prior_review(row)
    data={'id':row.id,'date':row.transaction_date,'account':meta['account'],'category':meta['category'],
          'account_label':ACCOUNTS[meta['account']],'category_label':CATEGORY[meta['category']][1],
          'type':CATEGORY[meta['category']][0],'amount':f'{Decimal(str(row.amount)):.2f}',
          'receipt_no':row.reference_no,'note':meta['note'],'status':row.status,
          'pool_adults':meta['pool_adults'],'pool_children':meta['pool_children'],
          'captured_at':row.transaction_at,'reviewed_at':review['reviewed_at'] if review else None}
    if 'pool_tariff' in meta:
        data['pool_tariff']=meta['pool_tariff']
    if owner:
        data['staff']=row.created_by
        data['reviewer']=review['reviewer'] if review else None
    return data

def duplicate(db,receipt,exclude=None,*,lock=False):
    from app.services.reception_payment_observation import _normalized_column
    # Case/separator variants of the same receipt are conflicting evidence,
    # not another cash entry. Serialize manual intake decisions across drawers
    # using the normalized identity, while read-only source checks stay read-only.
    normalized=re.sub(r'[^A-Za-z0-9]','',receipt).upper()
    if not normalized:
        return True
    if lock and db.get_bind().dialect.name=='postgresql':
        lock_id=int.from_bytes(hashlib.sha256(('daily-cash:'+normalized).encode()).digest()[:8],byteorder='big',signed=True)
        db.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':lock_id})
    q=select(MoneyTransaction.id).where(_normalized_column(MoneyTransaction.reference_no)==normalized)
    if exclude is not None:
        q=q.where(MoneyTransaction.id!=exclude)
    # A submitted online receipt is evidence, not money; nevertheless its
    # reference must hold any duplicate physical-cash entry/review. Check even
    # with the online feature disabled: disabling intake does not erase evidence.
    observed=select(ReceptionPaymentObservation.id).where(or_(
        ReceptionPaymentObservation.normalized_receipt_no==normalized,
        ReceptionPaymentObservation.normalized_online_reference==normalized,
        ReceptionPaymentObservation.normalized_credit_reference==normalized,
    )).limit(1)
    return (db.execute(q.limit(1)).scalar_one_or_none() is not None or
            db.execute(select(AccountTransfer.id).where(_normalized_column(AccountTransfer.reference_no)==normalized).limit(1)).scalar_one_or_none() is not None or
            db.execute(observed).scalar_one_or_none() is not None)

def own_scope(db,scope,user):
    grant=actor(db,scope,user)
    choices=[]
    for key,items in grant['accounts'].items():
        account(db,scope,key)
        for item in items:
            category(db,scope,item)
        choices.append({'key':key,'label':ACCOUNTS[key],'categories':[
            {'key':item,'label':CATEGORY[item][1],'type':CATEGORY[item][0]} for item in items]})
    day=business_today()
    rows=db.execute(select(MoneyTransaction).where(MoneyTransaction.external_source==SOURCE,
        MoneyTransaction.created_by==user.username,MoneyTransaction.transaction_date==day).order_by(MoneyTransaction.id.desc()).limit(100)).scalars().all()
    own=[project(row) for row in rows if row_meta(row)['actor']==user.id and row_meta(row)['staff']==grant['staff_id']]
    tariff={}
    if pool_tariff.enabled() and 'pool_sales' in grant['accounts'].get('pool_money',[]):
        tariff['pool_tariff']=pool_tariff.schedule(db,scope['accounts']['pool_money']['id'],day)
    return {**tariff,'mode':'staff','business_date':day,'accounts':choices,'entries':own,
            'close_status':'Opening and closing counts require verified custody and owner-approved opening evidence.',
            'online_status':'Online receipts use the separate evidence workflow after named receiving-account verification.',
            'transfer_status':'Use the authorized account transfer workflow; do not record a transfer as income or expense.'}

def submit(db,scope,user,payload):
    grant=actor(db,scope,user)
    captured=datetime.now(timezone.utc)
    if payload.business_date!=business_today(captured):
        fail(409,'Business day changed. Refresh before recording cash.')
    if payload.category not in grant['accounts'].get(payload.account,[]):
        fail(403,'Cash account or category is not assigned.')
    if payload.category=='pool_sales':
        if payload.pool_adults is None or payload.pool_children is None or payload.pool_adults+payload.pool_children<1:
            fail(422,'Enter the paid adult and child counts on this receipt.')
    elif payload.pool_adults is not None or payload.pool_children is not None:
        fail(422,'Admission counts are only for pool receipts.')
    row_account=account(db,scope,payload.account,lock=True)
    mapping=category(db,scope,payload.category)
    if CATEGORY[payload.category][2]!='manual':
        fail(403,'Use the authoritative workflow for this category.')
    ext_id=hashlib.sha256(payload.receipt_no.encode()).hexdigest()
    existing=db.execute(select(MoneyTransaction).where(MoneyTransaction.external_source==SOURCE,
        MoneyTransaction.external_id==ext_id)).scalar_one_or_none()
    if existing and (existing.created_by!=user.username or existing.financial_account_id!=row_account.id):
        fail(409,'Receipt already recorded or changed. Ask the owner to review.')
    original=row_meta(existing).get('pool_tariff',{}) if existing else None
    if not existing and payload.business_date!=business_today():
        fail(409,'Business day changed. Refresh before recording cash.')
    tariff=pool_tariff.for_entry(db,row_account.id,payload,original)
    metadata=marker(payload,grant,user,tariff)
    if existing:
        if (existing.created_by==user.username and existing.transaction_date==payload.business_date
                and existing.financial_account_id==row_account.id and row_meta(existing)==json.loads(metadata)
                and Decimal(str(existing.amount))==payload.amount and existing.reference_no==payload.receipt_no):
            return project(existing)
        fail(409,'Receipt already recorded or changed. Ask the owner to review.')
    if duplicate(db,payload.receipt_no,lock=True):
        fail(409,'Receipt exists. Ask the owner to check the original record.')
    direction='in' if CATEGORY[payload.category][0]=='Intake' else 'out'
    try:
        item=create_money_transaction(db,MoneyTransactionCreate(
            transaction_date=payload.business_date,transaction_at=captured.isoformat(timespec='seconds'),
            direction=direction,financial_account_id=row_account.id,
            module=mapping['module'],category=mapping['category'],subcategory=mapping['bucket'],level3_item=mapping['item'],
            amount=float(payload.amount),payment_method='cash',reference_no=payload.receipt_no,notes=metadata,
            status='pending_approval',auto_post_accounting=False,bir_include=False,allow_overdraw=False,
            external_source=SOURCE,external_id=ext_id),username=user.username,commit=False,ensure_defaults=False)
        # Existing canonical service's duplicate return is not an authorization.
        result=db.get(MoneyTransaction,item['id'])
        if (result.created_by!=user.username or row_meta(result)!=json.loads(metadata) or Decimal(str(result.amount))!=payload.amount
                or result.financial_account_id!=row_account.id or result.transaction_date!=payload.business_date or result.reference_no!=payload.receipt_no):
            db.rollback()
            fail(409,'Receipt already recorded. Refresh and ask the owner.')
        response=project(result)
        db.commit()
        return response
    except IntegrityError:
        db.rollback()
        fail(409,'Receipt may already be recorded. Refresh before retrying.')
    except ValueError as exc:
        db.rollback()
        # Canonical service errors can include owner balances/account names.
        fail(409,'Cash entry cannot be recorded. Ask the owner to review the account or closed day.')

def owner_scope(db,scope,user):
    reviewer(scope,user)
    rows=db.execute(select(MoneyTransaction).where(MoneyTransaction.external_source==SOURCE,
         MoneyTransaction.status=='pending_approval').order_by(MoneyTransaction.id.asc()).limit(100)).scalars().all()
    history=db.execute(select(MoneyTransaction).where(MoneyTransaction.external_source==SOURCE,
        MoneyTransaction.status.in_(['approved','posted','cancelled','reversed'])).order_by(MoneyTransaction.id.desc()).limit(25)).scalars().all()
    day=business_today()
    tariff={}
    if pool_tariff.enabled() and 'pool_money' in scope['accounts'] and 'pool_sales' in scope['categories']:
        tariff['pool_tariff']=pool_tariff.schedule(db,account(db,scope,'pool_money').id,day,True)
    return {**tariff,'mode':'owner','business_date':day,'entries':[project(row,True) for row in rows],
            'history':[project(row,True) for row in history],
            'categories':[{'key':k,'type':v[0],'label':v[1],'workflow':v[2]} for k,v in CATEGORY.items()]}

def owner_review(db,scope,user,transaction_id,payload):
    reviewer(scope,user)
    row=db.execute(select(MoneyTransaction).where(MoneyTransaction.id==transaction_id,
         MoneyTransaction.external_source==SOURCE).with_for_update().execution_options(populate_existing=True)).scalar_one_or_none()
    if not row:
        fail(404,'Cash entry not found.')
    meta=row_meta(row)
    if meta['actor']==user.id or row.created_by==user.username:
        fail(403,'The recorder cannot review their own entry.')
    if row.status!='pending_approval' or row.is_reversed:
        fail(409,'Entry has already been reviewed. Refresh the list.')
    reason=payload.reason.strip()
    if not reason or not reason.isprintable() or payload.decision not in {'approve','reject'}:
        fail(422,'Enter an independent review reason.')
    assigned=scope['accounts'].get(meta['account'])
    if not assigned or assigned['id']!=row.financial_account_id:
        fail(409,'Original cash account mapping changed. Hold for review.')
    locked_account=account(db,scope,meta['account'],lock=True)
    if payload.decision=='approve':
        # Do not autoconfirm from the staff submission or create another entry.
        if (not payload.receipt_no or payload.receipt_no.strip().upper()!=row.reference_no
                or payload.amount!=Decimal(str(row.amount))):
            fail(422,'Check the receipt and counted amount independently.')
        expected_direction='in' if CATEGORY[meta['category']][0]=='Intake' else 'out'
        # The screen shows the captured category's Money In / Money Out
        # meaning, not any later inconsistent ledger direction. Verify the
        # original pending receipt before applying a financial effect.
        if (CATEGORY[meta['category']][2]!='manual' or row.direction!=expected_direction
                or row.payment_method!='cash' or row.external_id!=hashlib.sha256(row.reference_no.encode()).hexdigest()
                or row.reversed_from_id is not None or row.posted_at is not None or row.approved_by is not None):
            fail(409,'Original cash receipt direction or source evidence changed. Hold for review.')
        if meta['category']=='pool_sales':
            if (payload.pool_adults is None or payload.pool_children is None or
                    (payload.pool_adults,payload.pool_children)!=(meta['pool_adults'],meta['pool_children'])):
                fail(422,'Check the paid adult and child quantities on the original receipt independently.')
            if 'pool_tariff' in meta:
                pool_tariff.verify_original(db,row,meta['pool_tariff'])
                reason += ' (rate check: '+meta['pool_tariff']['kind']+')'
            reason += f' (verified paid adults={payload.pool_adults}; paid children={payload.pool_children})'
        elif payload.pool_adults is not None or payload.pool_children is not None:
            fail(422,'Admission quantities apply only to pool receipts.')
        mapping=category(db,scope,meta['category'])
        if (row.module,row.category,row.subcategory,row.level3_item)!=tuple(mapping[k] for k in ('module','category','bucket','item')):
            fail(409,'Original category mapping changed. Hold for review.')
        if duplicate(db,row.reference_no,exclude=row.id,lock=True):
            fail(409,'Another record uses this receipt. Reconcile the original first.')
        if row.direction=='out' and Decimal(str(locked_account.current_balance or 0))<Decimal(str(row.amount)):
            fail(409,'Insufficient recorded cash. Reconcile before approval.')
    try:
        # Preserve authoritative cash-day/period checks and ledger effects.
        _ensure_cash_day_open(db,row.financial_account_id,row.transaction_date,action='review cash entry')
        ensure_date_unlocked(db,row.transaction_date,scope='bir',action='review cash entry')
        reviewed=datetime.now(timezone.utc)
        review={'reviewed_at':reviewed.isoformat(timespec='seconds'),'reviewer':user.username,
            'reviewer_id':user.id,'reason':reason}
        # Only new independent Ice Cream approvals contain original checked
        # amount and identity. Old reviews are never silently upgraded.
        if payload.decision=='approve' and meta['category']=='ice_cream_sales':
            review['ice_cream_receipt']=ice_cream_review_snapshot(row)
        audit=json.dumps(review,ensure_ascii=True,separators=(',',':'),sort_keys=True)
        action=CashflowActionPayload(action_date=business_today(reviewed),reason='Daily cash review '+audit)
        if payload.decision=='approve':
            approve_money_transaction(db,row.id,action,username=user.username)
        else:
            cancel_money_transaction(db,row.id,action,username=user.username)
        db.refresh(row)
        return project(row,True)
    except ValueError:
        db.rollback()
        fail(409,'Entry cannot be reviewed in this account or period.')
