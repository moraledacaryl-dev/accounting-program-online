"""Owner-only immutable proof for the CASH subset of Pool Money.

No payment postings, Operations export, or claim of complete admissions.
Online/mixed/other tender purpose and first-entry proof remain unavailable.
"""
from dataclasses import asdict
from datetime import date, datetime, time, timezone
from decimal import Decimal
from hashlib import sha256
import json, os, re, unicodedata
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError

from app.models.entities import AccountTransfer, MoneyTransaction as Tx, User
from app.models.cash_custody import CashCustodyObservation
from app.models.pool_cash_certification import PoolFirstEntryEvidence as Entry, PoolCashCloseEvidence as Close
from app.services import daily_cash_lane as lane
from app.services import cash_custody as custody
from app.services.reception_payment_observation import _photo, MAX_IMAGE
from app.services.pool_receipt_evidence import Approval, MANILA
from app.services.pool_day_certification import FirstEntry, rows_digest, _entries


def now(): return datetime.now(timezone.utc)
def stamp(t): return t.isoformat()
def canonical(obj):
    return json.dumps(obj,sort_keys=True,separators=(',',':'),ensure_ascii=True,default=lambda o:o.isoformat() if isinstance(o,(date,datetime)) else str(o),allow_nan=False)
def digest(obj): return sha256(canonical(obj).encode()).hexdigest()
def require(ok, message='Pool cash evidence requires review.'):
    if not ok: lane.fail(409,message)
def instant(s):
    try:
        t=datetime.fromisoformat(s) if isinstance(s,str) else s
        require(isinstance(t,datetime) and t.utcoffset() is not None)
        return t
    except (TypeError,ValueError): lane.fail(409,'Pool time is not verified.')


class EntryProof(BaseModel):
    model_config=ConfigDict(extra='forbid')
    business_date:date
    receipt_no:str=Field(min_length=1,max_length=120)
    amount:Decimal=Field(gt=0,le=Decimal('9999999.99'),decimal_places=2)
    adults:int=Field(ge=0,le=1000,strict=True)
    children:int=Field(ge=0,le=1000,strict=True)
    first_entry_at:datetime
    proof_note:str=Field(min_length=10,max_length=500)
    photo_mime:Literal['image/jpeg','image/png']
    photo_base64:str=Field(min_length=1,max_length=((MAX_IMAGE+2)//3)*4)
    request_key:UUID


class CloseProof(BaseModel):
    model_config=ConfigDict(extra='forbid')
    business_date:date
    custody_id:int=Field(gt=0,strict=True)
    prior_id:int|None=Field(default=None,gt=0,strict=True)
    expected_receipt_count:int=Field(ge=0,le=1000,strict=True)
    expected_cash:Decimal=Field(ge=0,le=Decimal('9999999.99'),decimal_places=2)
    proof_note:str=Field(min_length=10,max_length=500)
    request_key:UUID


def scope(db,user,day,lock=False):
    if os.getenv('ACCOUNTING_POOL_CASH_CERTIFICATION_ENABLED')!='true':
        lane.fail(404,'Pool cash proof unavailable.')
    cfg=lane.config()
    lane.reviewer(cfg,user)
    return source_binding(db,cfg,day,lock=lock)


def source_binding(db,cfg,day,lock=False):
    """Read the existing Pool account and window without acting as a reviewer."""
    if os.getenv('ACCOUNTING_POOL_CASH_CERTIFICATION_ENABLED')!='true':
        lane.fail(404,'Pool cash proof unavailable.')
    try:
        raw=json.loads(os.getenv('ACCOUNTING_POOL_CASH_WINDOW_JSON',''),object_pairs_hook=lane.pairs)
        require(set(raw)=={'key','start','end','mapping_revision'})
        require(isinstance(raw['key'],str) and re.fullmatch(r'[a-z][a-z0-9-]{0,24}',raw['key']))
        require(isinstance(raw['mapping_revision'],str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}',raw['mapping_revision']))
        require(all(isinstance(raw[k],str) and re.fullmatch(r'[0-9]{2}:[0-9]{2}',raw[k]) for k in ('start','end')))
        start=datetime.combine(day,time.fromisoformat(raw['start']),MANILA)
        end=datetime.combine(day,time.fromisoformat(raw['end']),MANILA)
        require(start<end and day<=now().astimezone(MANILA).date())
    except (ValueError,TypeError,KeyError,AttributeError): lane.fail(503,'Pool window setup not verified.')
    account=lane.account(db,cfg,'pool_money',lock=lock)
    require(account.account_type in {'cash_drawer','petty_cash'})
    for value in (account.name,account.code):
        normalized=''.join(c for c in unicodedata.normalize('NFKD',value.casefold()) if c.isalnum())
        require('poolcafe' not in normalized and 'cafepool' not in normalized)
    category=lane.category(db,cfg,'pool_sales')
    window=(day.isoformat()+':'+raw['key'],start,end)
    mapping=(category['module'],category['category'],category['bucket'],category['item'])
    binding={'window':[window[0],stamp(start),stamp(end)],'mapping_revision':raw['mapping_revision'],
             'account_id':account.id,'account_code':account.code,'taxonomy_id':category['id'],'category':list(mapping)}
    for model in (Entry,Close):
        conflict=db.execute(select(model.id).where(model.business_date==day.isoformat(),
            or_(model.account_id!=account.id,model.window_key!=window[0])).limit(1)).scalar_one_or_none()
        require(conflict is None,'Pool account or window changed after evidence was recorded. Hold for review.')
    return cfg,account,category,window,mapping,binding


def scoped_rows(db,day,account,mapping):
    # Our writes serialize on the canonical financial account. Do not take
    # row locks afterwards: existing payment/custody reviews take row locks
    # first and would create an inverse-order deadlock. A later source change
    # always invalidates the stored fingerprint rather than rewriting proof.
    match=and_(*(col==val for col,val in zip((Tx.module,Tx.category,Tx.subcategory,Tx.level3_item),mapping)))
    stmt=select(Tx).where(Tx.transaction_date==day.isoformat(),or_(Tx.financial_account_id==account.id,match)).order_by(Tx.id).limit(1001)
    rows=db.execute(stmt).scalars().all()
    require(len(rows)<=1000,'Too many receipts. Review the pool ledger.')
    result=[]
    for row in rows:
        require((row.module,row.category,row.subcategory,row.level3_item)==mapping and row.financial_account_id==account.id,
                'Pool account has non-pool items or another account has pool receipts. Review before closing.')
        require(row.external_source==lane.SOURCE and row.payment_method=='cash' and row.direction=='in'
                and row.is_reversed is False and row.reversed_from_id is None)
        require(not any((row.linked_record_type,row.linked_record_id,row.receivable_id,row.payable_id)))
        meta=lane.row_meta(row)
        require(meta['category']=='pool_sales' and meta['account']=='pool_money')
        # This is the canonical structured prefix, never the free-form note.
        require(row.notes.splitlines()[0]==json.dumps(meta,sort_keys=True,separators=(',',':'),ensure_ascii=True))
        require(row.reference_no and not lane.duplicate(db,row.reference_no,exclude=row.id))
        require(type(meta['pool_adults']) is int and type(meta['pool_children']) is int
                and 0<=meta['pool_adults']<=1000 and 0<=meta['pool_children']<=1000
                and meta['pool_adults']+meta['pool_children']>0)
        result.append((row,meta))
    # A linked correction can be dated after the source receipt and imported
    # before the original flag is synchronized. The original id, not its date,
    # determines whether gross-only receipt proof must be held.
    if result:
        original_ids=[row.id for row,_ in result]
        require(db.execute(select(Tx.id).where(Tx.reversed_from_id.in_(original_ids)).limit(1)).scalar_one_or_none() is None,
                'Pool cash receipt has linked reversal evidence. Review before closing.')
    return result


def check_original_rate(db, row, meta):
    if 'pool_tariff' in meta:
        lane.pool_tariff.verify_original(db, row, meta['pool_tariff'])


def approval(db,row,meta,window):
    check_original_rate(db, row, meta)
    require(row.status=='approved' and row.posted_at and row.approved_by)
    review=lane.prior_review(row)
    require(review and type(review['reviewer_id']) is int and review['reviewer']==row.approved_by)
    recorder=db.get(User,meta['actor'])
    reviewer=db.get(User,review['reviewer_id'])
    require(recorder and reviewer and recorder.id!=reviewer.id and recorder.username==row.created_by and reviewer.username==row.approved_by)
    reviewed=instant(review['reviewed_at'])
    captured=instant(row.transaction_at)
    require(window[1]<=captured<window[2] and captured<=reviewed<=now())
    audit=json.dumps(review,sort_keys=True,separators=(',',':'),ensure_ascii=True)
    require(row.notes.splitlines()[1:]==['Approved: Daily cash review '+audit])
    refhash=sha256(row.reference_no.encode()).hexdigest()
    require(row.external_id==refhash and row.reference_no==row.reference_no.strip().upper()
            and re.fullmatch(r'[A-Z0-9][A-Z0-9 ._/-]{0,119}',row.reference_no))
    cents=Decimal(str(row.amount))*100
    require(cents>0 and cents==cents.to_integral_value())
    require(re.fullmatch(r'[1-9][0-9]{0,18}',meta['staff']))
    return Approval(row.id,refhash,recorder.id,meta['staff'],reviewer.id,window[0],meta['pool_adults'],meta['pool_children'],int(cents))


def proof_input(payload,row,actor,photo_hash):
    return {'transaction_id':row.id,'owner_id':actor.id,'receipt_no':payload.receipt_no.strip().upper(),
            'business_date':payload.business_date.isoformat(),'amount':str(payload.amount.normalize()),
            'adults':payload.adults,'children':payload.children,'first_entry_at':stamp(instant(payload.first_entry_at)),
            'proof_note':payload.proof_note.strip(),'photo_sha256':photo_hash}


def save_entry(db,user,transaction_id,payload):
    cfg,account,category,window,mapping,binding=scope(db,user,payload.business_date,lock=True)
    rows=scoped_rows(db,payload.business_date,account,mapping)
    item=next(((row,meta) for row,meta in rows if row.id==transaction_id),None)
    if item is None: lane.fail(404,'Pool cash receipt unavailable.')
    row,meta=item
    a=approval(db,row,meta,window)
    require(a.recorder_id!=user.id and row.created_by!=user.username,'Independent owner review is required.')
    captured=instant(row.transaction_at)
    actual=instant(payload.first_entry_at)
    verified=now()
    require(window[1]<=actual<window[2] and max(actual,captured)<=verified,'First-entry time must be shown on the original receipt within this pool window.')
    require(payload.first_entry_at.utcoffset() is not None and payload.receipt_no.strip().upper()==row.reference_no
            and (payload.adults,payload.children)==(a.adults,a.children) and payload.amount*100==a.cash_centavos,
            'Check the receipt number, amount, and both admission counts independently.')
    require(payload.proof_note.strip().isprintable() and len(payload.proof_note.strip())>=10)
    photo,photo_hash=_photo(payload)
    require(photo and photo_hash)
    from app.models.pool_online_proof import PoolOnlineFirstEntryEvidence
    require(not db.execute(select(PoolOnlineFirstEntryEvidence.id).where(PoolOnlineFirstEntryEvidence.photo_sha256==photo_hash).limit(1)).first(),
            'This admission receipt is already attributed to an online payment. Hold for review.')
    request=proof_input(payload,row,user,photo_hash)
    source_hash=rows_digest([item])
    old=db.execute(select(Entry).where(Entry.owner_id==user.id,Entry.request_key==str(payload.request_key))).scalar_one_or_none()
    if old:
        data=json.loads(old.evidence_json)
        require(old.transaction_id==row.id and data['request']==request and data['binding']==binding
                and old.source_hash==source_hash and digest(data)==old.content_hash,'Receipt proof retry changed.')
        return {'id':old.id,'transaction_id':row.id,'status':'Cash receipt evidence recorded'}
    require(not db.execute(select(Entry.id).where(or_(Entry.transaction_id==row.id,Entry.photo_sha256==photo_hash))).scalar_one_or_none(),
            'Receipt proof is already recorded. Do not overwrite it.')
    first=FirstEntry(a,actual,captured,verified,photo_hash)
    data={'request':request,'binding':binding,'owner_username':user.username,'first_entry':asdict(first),
          'source_hash':source_hash,'basis':'owner_checked_original_receipt_showing_first_entry'}
    entry=Entry(transaction_id=row.id,owner_id=user.id,account_id=account.id,business_date=payload.business_date.isoformat(),
                window_key=window[0],request_key=str(payload.request_key),content_hash=digest(data),source_hash=source_hash,
                evidence_json=canonical(data),photo_mime=payload.photo_mime,photo_sha256=photo_hash,
                photo_bytes=photo,verified_at=stamp(verified))
    db.add(entry)
    try: db.flush();ident=entry.id;db.commit()
    except IntegrityError: db.rollback();lane.fail(409,'Pool receipt proof already exists. Refresh.')
    return {'id':ident,'transaction_id':row.id,'status':'Cash receipt evidence recorded'}


def read_entry(db,entry,row,meta,window,binding):
    data=json.loads(entry.evidence_json)
    require(entry.transaction_id==row.id and entry.account_id==binding['account_id'] and entry.window_key==window[0]
            and entry.business_date==row.transaction_date and digest(data)==entry.content_hash
            and data['binding']==binding and rows_digest([(row,meta)])==entry.source_hash==data['source_hash'],
            'Pool receipt changed after first-entry review.')
    require(entry.photo_sha256==sha256(entry.photo_bytes).hexdigest())
    from app.models.pool_online_proof import PoolOnlineFirstEntryEvidence
    require(not db.execute(select(PoolOnlineFirstEntryEvidence.id).where(PoolOnlineFirstEntryEvidence.photo_sha256==entry.photo_sha256).limit(1)).first(),
            'Admission receipt has conflicting online evidence. Hold for review.')
    first=data['first_entry'];a=approval(db,row,meta,window)
    require(asdict(a)==first['approval'] and entry.owner_id!=a.recorder_id and entry.owner_id==data['request']['owner_id']
            and entry.photo_sha256==first['first_entry_evidence_digest'] and first['approved_at']==entry.verified_at)
    verified_owner=db.get(User,entry.owner_id)
    require(verified_owner and verified_owner.username==data['owner_username'])
    return FirstEntry(a,instant(first['first_entry_at']),instant(first['recorded_at']),instant(first['approved_at']),entry.photo_sha256)


def require_transfer_free_day(db, day, account):
    transfers=db.execute(select(AccountTransfer.id).where(AccountTransfer.transfer_date==day.isoformat(),
        or_(AccountTransfer.from_account_id==account.id,AccountTransfer.to_account_id==account.id)).limit(1)).scalar_one_or_none()
    require(transfers is None,'Pool cash transfer or adjustment requires separate review. Close is held.')


def require_consistent_denominations(box):
    # Existing verified count records may carry optional piece evidence. Reuse
    # the exact capture-time typed model at every downstream read so a changed
    # or malformed breakdown cannot leave a gross-only close publishable.
    # Legacy denomination-free counts remain eligible under existing checks;
    # no missing composition is inferred, and historical hashes stay stable.
    try:
        for label,day in (('opening',box.business_date),('closing',box.closing_business_date)):
            counts=getattr(box,label+'_denominations')
            if counts is not None:
                custody.Actual(business_date=day,amount=getattr(box,label+'_amount'),
                    note=getattr(box,label+'_note'),denomination_counts=counts)
    except (ValueError,TypeError,AttributeError,ArithmeticError):
        lane.fail(409,'Stored Pool Money denomination evidence requires independent review. Close is held.')


def cash_snapshot(db,day,user,ctx,custody_id=None,lock=False):
    cfg,account,category,window,mapping,binding=ctx
    n=now()
    require(n>=window[2],'Pool operating window has not ended.')
    rows=scoped_rows(db,day,account,mapping)
    require_transfer_free_day(db, day, account)
    entries=db.execute(select(Entry).where(Entry.business_date==day.isoformat(),Entry.account_id==account.id,Entry.window_key==window[0]).order_by(Entry.id).limit(1001)).scalars().all()
    require(len(entries)<=1000)
    exact={x.transaction_id:x for x in entries}
    first=[];ids=[]
    for row,meta in rows:
        if row.status=='cancelled' and not row.approved_by and not row.posted_at: continue
        require(row.status=='approved' and row.id in exact,'Every approved pool cash receipt needs original first-entry proof.')
        evidence=exact.pop(row.id);first.append(read_entry(db,evidence,row,meta,window,binding));ids.append([evidence.id,evidence.content_hash])
    require(not exact,'Pool cash receipt changed or moved after proof.')
    # Use typed first-entry validation from #468, but never instantiate a
    # complete ClosedDay/ReceiptSnapshot while any tender source is unverified.
    # This is a physical-cash receipt subtotal, not total paid admissions.
    try:
        approvals=_entries(tuple(first),rows,window,user.id,n)
    except (ValueError,TypeError,AttributeError,KeyError,ArithmeticError): lane.fail(409,'Cash receipt evidence is incomplete or changed.')
    receipts=[{'transaction_id':a.transaction_id,'reference_digest':a.reference_digest,
               'cash_centavos':a.cash_centavos,'adults':a.adults,'children':a.children} for a in approvals]
    require(len({r['reference_digest'] for r in receipts})==len(receipts))
    custody_cfg=custody.scope()
    custody_box=lane.account(db,custody_cfg,'pool_money',lock=lock)
    require(custody_box.id==account.id and custody_box.code==account.code)
    stmt=select(CashCustodyObservation).where(CashCustodyObservation.account_id==account.id,
        or_(CashCustodyObservation.business_date==day.isoformat(),CashCustodyObservation.closing_business_date==day.isoformat())).limit(3)
    boxes=db.execute(stmt).scalars().all()
    require(len(boxes)==1,'One independently verified Pool Money opening and closing count must cover the operating window.')
    box=boxes[0]
    require(custody_id is None or custody_id==box.id)
    require(box.active_account_id is None and box.review_decision=='verified' and box.reviewer_id!=box.actor_id
            and box.reviewer_id is not None and box.actor_id!=user.id and box.reviewer_username
            and box.account_key=='pool_money' and box.account_code==account.code
            and box.business_date==box.closing_business_date==day.isoformat()
            and box.closing_amount is not None and instant(box.opened_at)<=window[1]
            and window[2]<=instant(box.closed_at)<=instant(box.reviewed_at)<=n,
            'Pool cash custody has not been independently verified for this same full window.')
    require_consistent_denominations(box)
    cents=sum(x['cash_centavos'] for x in receipts)
    require((box.closing_amount-box.opening_amount)*100==cents,'Pool Money count does not match verified cash receipts. Review discrepancy.')
    box_data={k:getattr(box,k) for k in ('id','account_id','account_code','actor_id','actor_username','staff_id',
                                       'opening_amount','closing_amount','opened_at','closed_at','reviewer_id',
                                       'reviewer_username','reviewed_at','review_decision','review_reason','opening_note','closing_note')}
    return {'binding':binding,'receipt_ids':ids,'source_hash':rows_digest(rows),'receipts_hash':digest(receipts),
            'custody_id':box.id,'custody_hash':digest(box_data),'cash_centavos':cents,'receipt_count':len(receipts),
            'adults':sum(r['adults'] for r in receipts),'children':sum(r['children'] for r in receipts)}


def latest(db,day,account_id,window_key):
    return db.execute(select(Close).where(Close.business_date==day.isoformat(),Close.account_id==account_id,
        Close.window_key==window_key).order_by(Close.revision.desc()).limit(1)).scalar_one_or_none()


def close_day(db,user,payload):
    ctx=scope(db,user,payload.business_date,lock=True)
    account=ctx[1];window=ctx[3]
    result=cash_snapshot(db,payload.business_date,user,ctx,payload.custody_id,lock=True)
    require(payload.expected_receipt_count==result['receipt_count'] and payload.expected_cash*100==result['cash_centavos'],
            'Independently verify the receipt register count and total cash.')
    note=payload.proof_note.strip();require(len(note)>=10 and note.isprintable())
    request={'custody_id':payload.custody_id,'prior_id':payload.prior_id,'count':payload.expected_receipt_count,
             'cash_centavos':int(payload.expected_cash*100),'note':note}
    old=db.execute(select(Close).where(Close.owner_id==user.id,Close.request_key==str(payload.request_key))).scalar_one_or_none()
    if old:
        data=json.loads(old.evidence_json)
        require(data['proof']==result and data['request']==request and digest(data)==old.content_hash,'Close retry changed.')
        return project_close(old,data)
    prior=latest(db,payload.business_date,account.id,window[0])
    require((prior.id if prior else None)==payload.prior_id,'Pool close changed. Review the latest record.')
    verified=stamp(now())
    data={'proof':result,'request':request,'owner_id':user.id,'owner_username':user.username,'verified_at':verified}
    entry=Close(account_id=account.id,custody_id=payload.custody_id,owner_id=user.id,business_date=payload.business_date.isoformat(),
                window_key=window[0],revision=(prior.revision+1 if prior else 1),previous_id=prior.id if prior else None,
                request_key=str(payload.request_key),content_hash=digest(data),evidence_json=canonical(data),verified_at=verified)
    db.add(entry)
    try:db.flush();response=project_close(entry,data);db.commit();return response
    except IntegrityError:db.rollback();lane.fail(409,'Pool cash close changed. Refresh.')


def project_close(row,data):
    p=data['proof']
    return {'id':row.id,'revision':row.revision,'verified_at':row.verified_at,'cash_centavos':p['cash_centavos'],
            'receipt_count':p['receipt_count'],'adults':p['adults'],'children':p['children'],
            'status':'Cash proof only','other_tenders':'Unavailable','complete':False}



def transfer_review(db,day,account):
    """Expose the exact held canonical movements; never certify or add to receipts.

    Ordinary transfer rows do not establish independent physical handover.
    In particular, a posted row can have the same creator/approver and its
    movement timestamp may be timezone-less. Original vouchers and custody
    still have to be independently proved before transfer days can close.
    """
    rows=db.execute(select(AccountTransfer).where(AccountTransfer.transfer_date==day.isoformat(),
        or_(AccountTransfer.from_account_id==account.id,AccountTransfer.to_account_id==account.id))
        .order_by(AccountTransfer.id).limit(101)).scalars().all()
    records=[]
    for row in rows[:100]:
        try:
            amount=Decimal(str(row.amount))
            amount_text=str(amount) if amount.is_finite() and amount>0 else None
        except (ArithmeticError,ValueError,TypeError):
            amount_text=None
        records.append({'id':row.id,'reference_no':row.reference_no,
            'from_account_id':row.from_account_id,'to_account_id':row.to_account_id,
            'movement_time_reported':row.transfer_at,'amount_reported':amount_text,
            'status_reported':row.status,'reversed':bool(row.is_reversed or row.reversed_from_id),
            'distinct_ledger_actors':bool(row.created_by and row.approved_by and row.created_by!=row.approved_by)})
    return {'state':'held' if rows else 'none','records':records,'truncated':len(rows)>100}

def day_status(db,user,day):
    ctx=scope(db,user,day,lock=True);account=ctx[1];window=ctx[3];mapping=ctx[4];binding=ctx[5]
    rows=scoped_rows(db,day,account,mapping)
    proofs=db.execute(select(Entry).where(Entry.business_date==day.isoformat(),Entry.account_id==account.id,
                                          Entry.window_key==window[0]).limit(1001)).scalars().all()
    require(len(proofs)<=1000)
    by_tx={p.transaction_id:p for p in proofs}
    receipts=[]
    for row,meta in rows:
        evidence=by_tx.get(row.id)
        valid=False
        if evidence:
            try: read_entry(db,evidence,row,meta,window,binding);valid=True
            except Exception as error:
                # Only expected proof conflicts may be presented as held.
                from fastapi import HTTPException
                if not isinstance(error,(HTTPException,ValueError,TypeError,AttributeError,KeyError,ArithmeticError)):raise
        receipts.append({'id':row.id,'receipt_no':row.reference_no,'amount':str(row.amount),
                         'adults':meta['pool_adults'],'children':meta['pool_children'],'status':row.status,
                         'proof_id':evidence.id if evidence else None,'proof_valid':valid})
    prior=latest(db,day,account.id,window[0]);closed=None;reason='Cash close proof not yet recorded.'
    if prior:
        try:
            data=json.loads(prior.evidence_json)
            require(digest(data)==prior.content_hash)
            current=cash_snapshot(db,day,user,ctx,prior.custody_id,lock=True)
            require(current==data['proof'],'Cash close evidence changed. Re-review.')
            closed=project_close(prior,data);reason=None
        except Exception as error:
            from fastapi import HTTPException
            if not isinstance(error,(HTTPException,ValueError,TypeError,AttributeError,KeyError,ArithmeticError)):raise
            reason='Cash close requires review. No current subtotal is assumed.'
    candidates=db.execute(select(CashCustodyObservation).where(CashCustodyObservation.account_id==account.id,
        or_(CashCustodyObservation.business_date==day.isoformat(),CashCustodyObservation.closing_business_date==day.isoformat())).limit(3)).scalars().all()
    box=None
    if len(candidates)==1 and candidates[0].account_key=='pool_money' and candidates[0].account_code==account.code:
        c=candidates[0];box={'id':c.id,'opening':str(c.opening_amount),'closing':str(c.closing_amount) if c.closing_amount is not None else None,
                            'reviewed':c.review_decision=='verified','opened_at':c.opened_at,'closed_at':c.closed_at}
    transfer_hold=transfer_review(db,day,account)
    if transfer_hold['state']=='held':
        closed=None
        reason='Pool Money transfer evidence requires independent review. Close remains held.'
    return {'business_date':day.isoformat(),'window':binding['window'],'receipts':receipts,'custody':box,
            'transfer_review':transfer_hold,
            'latest_close_id':prior.id if prior else None,'cash_close':closed,'hold_reason':reason,
            'payment_reconciliation':'Unavailable: online/mixed/other tender pool purpose not yet verified.'}
