"""Complete recorded Pool receipt register proof, independent of Security tally."""
import base64,binascii,json,os,re,tempfile
from datetime import date,datetime,timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated,Literal
from uuid import UUID
from hashlib import sha256

from fastapi import HTTPException
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import and_,or_,select
from sqlalchemy.exc import IntegrityError

from app.models.entities import FinancialAccount,MoneyTransaction as Tx,TaxonomyNode,User
from app.models.reception_payment import ReceptionPaymentObservation as Observation,ReceptionPaymentDecision
from app.models.pool_cash_certification import PoolFirstEntryEvidence as CashEntry
from app.models.pool_online_proof import PoolOnlineFirstEntryEvidence as OnlineEntry
from app.models.pool_online_canonical_link import PoolOnlineCanonicalLink as OnlineLink
from app.models.pool_complete_day import PoolCompleteDayEvidence as Certificate
from app.services import pool_cash_certification as cash,pool_online_purpose as online
from app.services import reception_payment_observation as payment
from app.services import reception_daily_scope as policy
from app.services.attachment_security_service import inspect_attachment_content,scan_quarantined_file

TENDERS=('cash','gcash','bank_transfer')
MAX_REGISTER=5*1024*1024
POSINT=Annotated[int,Field(strict=True,gt=0)]

def now():return datetime.now(timezone.utc)
def require(ok,message='Complete Pool register evidence requires review.'):
    if not ok:cash.lane.fail(409,message)
def canonical(data):return online.canonical(data)
def digest(data):return online.digest(data)
def enabled():return os.getenv('ACCOUNTING_POOL_COMPLETE_DAY_ENABLED')=='true'


class Totals(BaseModel):
    model_config=ConfigDict(extra='forbid')
    receipt_count:int=Field(ge=0,le=1000,strict=True)
    adults:int=Field(ge=0,le=100000,strict=True)
    children:int=Field(ge=0,le=100000,strict=True)
    centavos:int=Field(ge=0,le=10_000_000_000,strict=True)


class RegisterProof(BaseModel):
    model_config=ConfigDict(extra='forbid')
    business_date:date
    prior_id:POSINT|None=None
    selected_transaction_ids:list[POSINT]=Field(max_length=1000)
    totals:dict[Literal['cash','gcash','bank_transfer'],Totals]
    no_adjustments:Literal[True]
    registry_note:str=Field(min_length=10,max_length=1000)
    register_mime:Literal['image/jpeg','image/png','application/pdf']
    register_base64:str=Field(min_length=1,max_length=((MAX_REGISTER+2)//3)*4)
    request_key:UUID


def checked_policy():
    if not enabled():cash.lane.fail(404,'Complete Pool register unavailable.')
    try:
        p=json.loads(os.getenv('ACCOUNTING_POOL_COMPLETE_SOURCE_POLICY_JSON',''),object_pairs_hook=policy._unique_pairs)
        require(set(p)=={'revision','scope','receipt_sources','tenders'})
        require(isinstance(p['revision'],str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}',p['revision']))
        require(p['scope']=='hidden_oasis_pool' and isinstance(p['receipt_sources'],list)
                and sorted(p['receipt_sources'])==['daily_cash_staff','reception_payment_observations']
                and isinstance(p['tenders'],list) and sorted(p['tenders'])==sorted(TENDERS))
        return p
    except (ValueError,TypeError,KeyError,AttributeError):cash.lane.fail(503,'Complete Pool source policy is not verified.')


def complete_scope(db,user,day,lock=False):
    p=checked_policy()
    require(online.enabled(),'Pool online receipt purpose is unavailable.')
    policy.reviewer_actor(db,payment.require_payment_scope(db),user.id)
    ctx=cash.scope(db,user,day)
    result=source_binding(db,day,p,ctx)
    if lock:
        dest=result[1]
        # Mirror existing accounting sorted-account locks; avoid account/row
        # inversions. Export additionally reads a consistent DB snapshot.
        ids=sorted({ctx[1].id,*dest})
        locked=db.execute(select(FinancialAccount.id).where(FinancialAccount.id.in_(ids)).order_by(FinancialAccount.id).with_for_update()).scalars().all()
        require(locked==ids)
        check=cash.scope(db,user,day)
        locked_result=source_binding(db,day,p,check)
        require(locked_result[3]==result[3])
        return locked_result
    return result


def source_binding(db,day,p,ctx):
    dest=payment._destinations(db)
    aliases=payment._reported_destinations(db,dest)
    require(len(aliases)==5 and {x['id'] for x in aliases.values()}==set(dest),
            'Every verified online receiving account must belong to the complete reviewed source scope.')
    taxonomy=online.taxonomy(db)
    w=ctx[3]
    require(online.window(day)=={'pool_service_date':day,'pool_window_key':w[0],'pool_window_start':w[1].isoformat(),
                                'pool_window_end':w[2].isoformat(),'pool_mapping_revision':ctx[5]['mapping_revision']},
            'Cash and online Pool windows do not match.')
    scope={'policy':p,'cash':ctx[5],'online_taxonomy':taxonomy,'online_destinations':list(dest.values()),
           'friendly_destinations':[aliases[k] for k in sorted(aliases)]}
    return ctx,dest,taxonomy,scope


def configuration_revision(scope):
    """Pin the reviewed mappings and Manila wall-clock window across business dates."""
    key, start, end = scope['cash']['window']
    window = [key.split(':', 1)[1], start.split('T', 1)[1], end.split('T', 1)[1]]
    return digest({**scope, 'cash': {**scope['cash'], 'window': window}})


def other_evidence(db,row,dest,pool_mappings):
    """Do not silently exclude a legacy/unposted/unknown-purpose receipt."""
    require(row.payment_purpose=='other' and row.status=='linked_existing' and row.existing_transaction_id is not None,
            'An online payment has no independently linked non-Pool purpose. Complete close is held.')
    # The explicit Other choice is part of the original submission.  Do not
    # exclude a row whose reported receipt or purpose has changed since capture.
    require(all(getattr(row,key) is None for key in online.POOLFIELDS[1:])
            and all(getattr(row,key) is not None for key in ('reported_destination_key',
                'reported_destination_label','reported_destination_account_id','reported_destination_account_code')),
            'Original non-Pool payment report is unavailable or changed.')
    original=payment._key(dict(
        payment_date=row.business_date.isoformat(),method=row.method,amount=format(row.amount,'.2f'),
        online_reference=row.online_reference,receipt=row.issuer_receipt_no,
        missing_reason=row.missing_reference_reason,booking_reference=row.booking_reference,
        folio_reference=row.folio_reference,note=row.note,photo_sha=row.photo_sha256,
        reported_destination=dict(key=row.reported_destination_key,label=row.reported_destination_label,
                                  id=row.reported_destination_account_id,code=row.reported_destination_account_code),
        purpose={'payment_purpose':'other'}))
    require(original==row.payload_hash
            and (sha256(row.photo_bytes).hexdigest() if row.photo_bytes else None)==row.photo_sha256
            and row.normalized_receipt_no==payment._normalized_ref(row.issuer_receipt_no)
            and row.normalized_online_reference==payment._normalized_ref(row.online_reference)
            and row.normalized_credit_reference==payment._normalized_ref(row.verified_credit_reference)
            and not db.execute(select(OnlineEntry.id).where(OnlineEntry.observation_id==row.id).limit(1)).first()
            and not db.execute(select(OnlineLink.id).where(OnlineLink.observation_id==row.id).limit(1)).first(),
            'Original non-Pool payment report is unavailable or changed.')
    tx=db.get(Tx,row.existing_transaction_id)
    require(tx and tx.direction=='in' and tx.status in {'approved','posted'} and tx.posted_at
            and tx.is_reversed is False and tx.reversed_from_id is None)
    mapping=(tx.module,tx.category,tx.subcategory,tx.level3_item)
    require(mapping not in pool_mappings and mapping[0] and mapping[1] and db.execute(select(TaxonomyNode.id).where(
        TaxonomyNode.is_active.is_(True),TaxonomyNode.module_slug==mapping[0],TaxonomyNode.category==mapping[1],
        TaxonomyNode.bucket==mapping[2],TaxonomyNode.item==mapping[3]).limit(1)).first(),
        'Other payment has no explicit non-Pool category.')
    account=dest.get(row.verified_receiving_account_id)
    require(account and account['code']==row.verified_receiving_account_code and account['method']==row.method)
    require(tx.financial_account_id==account['id'] and row.verified_credit_date is not None
            and tx.transaction_date==row.verified_credit_date.isoformat() and tx.payment_method==row.method
            and Decimal(str(tx.amount))==row.amount and row.verified_credit_reference
            and payment._normalized_ref(tx.reference_no)==payment._normalized_ref(row.verified_credit_reference))
    decision=db.execute(select(ReceptionPaymentDecision).where(ReceptionPaymentDecision.observation_id==row.id,ReceptionPaymentDecision.revision==row.revision)).scalar_one_or_none()
    require(online._decision_matches(decision,row,row.reviewer_id) and decision.action=='link_existing'
            and decision.existing_transaction_id==tx.id and row.actor_id!=row.reviewer_id)
    # Related booking/folio records may legitimately carry the same reference.
    # Require this *one* canonical non-Pool money record and no other online
    # evidence with the credit; explicit taxonomy, not booking notes, excludes it.
    refs={payment._normalized_ref(x) for x in (row.verified_credit_reference,row.issuer_receipt_no) if x}
    require(not db.execute(select(Tx.id).where(Tx.id!=tx.id,payment._normalized_column(Tx.reference_no).in_(refs)).limit(1)).first()
            and not payment._other_observation_candidates(db,(row.verified_credit_reference,row.issuer_receipt_no),row.id))
    return digest({'observation':row.id,'purpose':row.payment_purpose,'payload_hash':row.payload_hash,'revision':row.revision,
        'reviewer':row.reviewer_id,'transaction':{k:getattr(tx,k) for k in ('id','financial_account_id','transaction_date','amount','payment_method',
            'reference_no','module','category','subcategory','level3_item','status','is_reversed','reversed_from_id','posted_at','notes')}})


def check_cash_reference(db, tx):
    # Exclude only this receipt's own ledger entry. A settlement, folio or
    # upstream payment can reuse the reference without another cash entry.
    require(not payment._reference_candidates(db, (tx.reference_no,), exclude_tx_id=tx.id),
            'Another source uses this Pool cash receipt. Review the original before closing.')


def build_source(db,user,day,lock=False):
    ctx,dest,taxonomy,scope=complete_scope(db,user,day,lock=lock)
    w=ctx[3];account=ctx[1]
    require(now()>=w[2],'The operating window has not ended.')
    old=cash.latest(db,day,account.id,w[0])
    require(old is not None,'Complete and independently verify the Pool Money cash close first.')
    current=cash.cash_snapshot(db,day,user,ctx,old.custody_id)
    cd=json.loads(old.evidence_json)
    require(digest(cd)==old.content_hash and cd['proof']==current,'Pool Money cash close proof changed.')
    members=[]
    for tx,marker in cash.scoped_rows(db,day,account,ctx[4]):
        if tx.status=='cancelled' and not tx.approved_by and not tx.posted_at:continue
        check_cash_reference(db, tx)
        proof=db.execute(select(CashEntry).where(CashEntry.transaction_id==tx.id)).scalar_one_or_none()
        require(proof is not None)
        first=cash.read_entry(db,proof,tx,marker,w,ctx[5]);a=first.approval
        members.append({'transaction_id':tx.id,'receipt_no':tx.reference_no,'method':'cash','adults':a.adults,'children':a.children,
                        'centavos':a.cash_centavos,'evidence_hash':proof.content_hash,'source_hash':proof.source_hash})
    require(len(members)==current['receipt_count'] and sum(x['centavos'] for x in members)==current['cash_centavos']
            and sum(x['adults'] for x in members)==current['adults'] and sum(x['children'] for x in members)==current['children'])
    mappings={ctx[4],tuple(taxonomy[k] for k in ('module','category','bucket','item'))}
    observations=db.execute(select(Observation).where(or_(Observation.business_date==day,Observation.pool_service_date==day)).order_by(Observation.id).limit(1001)).scalars().all()
    require(len(observations)<=1000,'Too many observations; source review required.')
    excluded=[]
    for row in observations:
        if row.payment_purpose!='pool':
            excluded.append(other_evidence(db,row,dest,mappings));continue
        require(row.pool_service_date==day and row.business_date==day and row.verified_credit_date==day and row.method in TENDERS[1:]
                and online.verification(db,row)=='verified_linked','A Pool online receipt is pending, ambiguous, or not linked to a verified posted credit.')
        proof=db.execute(select(OnlineEntry).where(OnlineEntry.observation_id==row.id)).scalar_one()
        link=db.execute(select(OnlineLink).where(OnlineLink.observation_id==row.id)).scalar_one_or_none()
        members.append({'transaction_id':row.existing_transaction_id,'receipt_no':row.issuer_receipt_no,'method':row.method,
                        'adults':row.pool_adults,'children':row.pool_children,'centavos':int(row.amount*100),
                        'evidence_hash':proof.evidence_hash,'source_hash':link.evidence_hash if link else proof.canonical_hash})
    members.sort(key=lambda x:x['transaction_id'])
    ids=[x['transaction_id'] for x in members];refs=[payment._normalized_ref(x['receipt_no']) for x in members]
    require(len(ids)<=1000 and len(ids)==len(set(ids)) and all(refs) and len(refs)==len(set(refs)))
    require(len({x['evidence_hash'] for x in members})==len(ids))
    # Exact receipt membership across every explicitly mapped Pool taxonomy,
    # including any unexpected account/source. Never merge a POS mirror.
    predicate=or_(*(and_(*(col==value for col,value in zip((Tx.module,Tx.category,Tx.subcategory,Tx.level3_item),m))) for m in mappings))
    ledger=db.execute(select(Tx).where(Tx.transaction_date==day.isoformat(),predicate).order_by(Tx.id).limit(1001)).scalars().all()
    require(len(ledger)<=1000)
    eligible=[]
    for tx in ledger:
        if tx.external_source==cash.lane.SOURCE and tx.financial_account_id==account.id and tx.status=='cancelled' and not tx.approved_by and not tx.posted_at and not tx.is_reversed:
            continue
        require(tx.status in {'posted','approved'} and tx.posted_at and tx.is_reversed is False and tx.reversed_from_id is None,
                'Unresolved Pool ledger receipt, adjustment or reversal.')
        eligible.append(tx.id)
    require(sorted(eligible)==ids,'Pool canonical receipt register membership differs from Accounting evidence.')
    totals={}
    for method in TENDERS:
        rows=[x for x in members if x['method']==method]
        totals[method]={'receipt_count':len(rows),'adults':sum(x['adults'] for x in rows),
                        'children':sum(x['children'] for x in rows),'centavos':sum(x['centavos'] for x in rows)}
    require(sum(x['adults']+x['children'] for x in totals.values())<=100000 and sum(x['centavos'] for x in totals.values())<=10_000_000_000)
    return {'scope':scope,'mapping_revision':digest(scope),'window_key':w[0],'starts_at':w[1].isoformat(),'ends_at':w[2].isoformat(),
            'business_date':day.isoformat(),'cash_close_id':old.id,'cash_close_hash':old.content_hash,
            'members':members,'non_pool_exclusion_hash':digest(excluded),'totals':totals}


def scan_register(payload):
    try:
        data=base64.b64decode(payload.register_base64,validate=True)
        require(0<len(data)<=MAX_REGISTER,'Register attachment exceeds 5 MB or is empty.')
        ext={'application/pdf':'.pdf','image/jpeg':'.jpg','image/png':'.png'}[payload.register_mime]
        inspected=inspect_attachment_content('register'+ext,data,payload.register_mime)
    except (ValueError,binascii.Error,KeyError):cash.lane.fail(422,'Register PDF or image is invalid.')
    with tempfile.TemporaryDirectory(prefix='pool-register-') as folder:
        p=Path(folder)/('register'+inspected.extension);p.write_bytes(data);scan_quarantined_file(p)
    return data,sha256(data).hexdigest()


def latest(db,day):
    rows=db.execute(select(Certificate).where(Certificate.business_date==day.isoformat()).order_by(Certificate.revision.desc()).limit(2)).scalars().all()
    if len(rows)>1:require(rows[0].window_key==rows[1].window_key,'Pool register window changed. Hold.')
    return rows[0] if rows else None


def issue(db,user,payload):
    current=build_source(db,user,payload.business_date,lock=True)
    require(set(payload.totals)==set(TENDERS) and {k:v.model_dump() for k,v in payload.totals.items()}==current['totals'],
            'Independently checked register totals do not match the canonical receipts.')
    ids=payload.selected_transaction_ids
    require(len(ids)==len(set(ids)) and sorted(ids)==[x['transaction_id'] for x in current['members']],
            'Select every exact matching receipt from the original complete register.')
    require(payload.no_adjustments is True,'Adjustments, discounts, refunds, mixed or unused admissions need separate proof.')
    note=payload.registry_note.strip();require(note.isprintable() and len(note)>=10)
    data,hash_value=scan_register(payload)
    request={'ids':sorted(ids),'totals':{k:v.model_dump() for k,v in payload.totals.items()},'note':note,
             'prior_id':payload.prior_id,'register_sha256':hash_value,'no_adjustments':True}
    prior_request=db.execute(select(Certificate).where(Certificate.owner_id==user.id,Certificate.request_key==str(payload.request_key))).scalar_one_or_none()
    if prior_request:
        info=json.loads(prior_request.evidence_json)
        require(info['request']==request and info['source']==current and digest(info)==prior_request.content_hash,'Register retry changed.')
        return {'id':prior_request.id,'revision':prior_request.revision,'status':'Register certificate recorded'}
    old=latest(db,payload.business_date)
    require((old.id if old else None)==payload.prior_id and (old is None or old.window_key==current['window_key']),'Register certificate changed. Refresh review.')
    verified_at=now().isoformat()
    info={'source':current,'request':request,'owner_id':user.id,'owner_username':user.username,'verified_at':verified_at}
    row=Certificate(business_date=payload.business_date.isoformat(),window_key=current['window_key'],owner_id=user.id,cash_close_id=current['cash_close_id'],
        revision=old.revision+1 if old else 1,previous_id=old.id if old else None,request_key=str(payload.request_key),
        evidence_json=canonical(info),content_hash=digest(info),register_mime=payload.register_mime,register_sha256=hash_value,
        register_bytes=data,verified_at=verified_at)
    db.add(row)
    try:db.flush();result={'id':row.id,'revision':row.revision,'status':'Register certificate recorded'};db.commit();return result
    except IntegrityError:db.rollback();cash.lane.fail(409,'Register or review request already recorded. Refresh.')


def verified(db,day,cert=None,user=None):
    cert=cert or latest(db,day)
    require(cert is not None,'Complete register certificate unavailable.')
    owner=db.get(User,cert.owner_id)
    require(owner and (user is None or user.id==owner.id),'Named complete register reviewer unavailable.')
    current=build_source(db,owner,day)
    data=json.loads(cert.evidence_json)
    require(digest(data)==cert.content_hash and sha256(cert.register_bytes).hexdigest()==cert.register_sha256
            and data['owner_id']==owner.id and data['owner_username']==owner.username and data['verified_at']==cert.verified_at
            and data['request']['register_sha256']==cert.register_sha256 and data['request']['no_adjustments'] is True
            and data['source']==current and current['window_key']==cert.window_key and current['cash_close_id']==cert.cash_close_id)
    require(data['request']['ids']==[x['transaction_id'] for x in current['members']] and data['request']['totals']==current['totals'])
    require(datetime.fromisoformat(current['ends_at'])<=datetime.fromisoformat(cert.verified_at)<=now())
    return current


def owner_day(db,user,day):
    # Owner-only, even when scope is unavailable; do not expose generic bank data.
    checked_policy();cash.lane.reviewer(cash.lane.config(),user);policy.reviewer_actor(db,payment.require_payment_scope(db),user.id)
    cert=latest(db,day)
    try: source=build_source(db,user,day)
    except HTTPException as e:return {'business_date':day.isoformat(),'candidate':None,'complete':False,'hold_reason':str(e.detail),'certificate_id':cert.id if cert else None}
    except (ValueError,TypeError,KeyError,AttributeError,ArithmeticError):return {'business_date':day.isoformat(),'candidate':None,'complete':False,'hold_reason':'Complete source evidence requires review.','certificate_id':cert.id if cert else None}
    complete=False
    if cert:
        try:verified(db,day,cert,user);complete=True
        except (HTTPException,ValueError,TypeError,KeyError,AttributeError,ArithmeticError):pass
    return {'business_date':day.isoformat(),'candidate':{'window_key':source['window_key'],'starts_at':source['starts_at'],'ends_at':source['ends_at'],
            'members':[{k:x[k] for k in ('transaction_id','receipt_no','method','adults','children','centavos')} for x in source['members']],
            'totals':source['totals']},'complete':complete,'certificate_id':cert.id if cert else None,
            'hold_reason':None if complete else 'Independent original complete receipt register is required.'}


def receipt_projection(db,day):
    source=verified(db,day)
    result=[]
    for member in source['members']:
        rid='accounting:pool-receipt:'+str(member['transaction_id'])
        # Gross is the actual unadjusted, settled receipt amount, not inferred
        # list price; the independently checked register excludes adjustments.
        lines=[{'line_id':rid+':'+kind,'category':'chargeable_'+kind,'quantity':member[key],'unused_refunded':0}
               for kind,key in (('adult','adults'),('child','children')) if member[key]]
        cents=member['centavos'];is_cash=member['method']=='cash'
        result.append({'receipt_id':rid,'lines':lines,'gross_centavos':cents,'discount_centavos':0,
                       'cash_received':cents if is_cash else 0,'online_received':0 if is_cash else cents,
                       'cash_refunded':0,'online_refunded':0,'status':'settled'})
    mapping = source['mapping_revision']
    if os.getenv('ACCOUNTING_POOL_RECEIPTS_STABLE_MAPPING_ENABLED') == 'true':
        mapping = configuration_revision(source['scope'])
    return {'source':'accounting_admission_receipts','window_key':source['window_key'],'starts_at':source['starts_at'],'ends_at':source['ends_at'],
            'fetched_at':now().isoformat(),'mapping_revision':mapping,'complete':True,'receipts':result}
