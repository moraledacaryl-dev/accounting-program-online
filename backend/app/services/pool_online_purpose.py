"""Pool-specific ONLINE observation purpose and independent receipt evidence.

This never posts money, guesses legacy purpose or produces a full day certificate.
"""
from datetime import date, datetime, time, timezone
from decimal import Decimal
from hashlib import sha256
import json, os, re
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import BaseModel,ConfigDict,Field
from uuid import UUID
from sqlalchemy import select,func,update
from sqlalchemy.exc import IntegrityError
from app.models.entities import MoneyTransaction, TaxonomyNode, User
from app.models.reception_payment import ReceptionPaymentObservation as Observation, ReceptionPaymentDecision
from app.models.pool_online_proof import PoolOnlineFirstEntryEvidence as Proof
from app.models.pool_online_canonical_link import PoolOnlineCanonicalLink as Link
from app.models.pool_cash_certification import PoolFirstEntryEvidence as CashProof
from app.services.pool_receipt_evidence import MANILA
from app.services import reception_daily_scope as policy, pool_online_tariff as prices

def fail(code,message):raise HTTPException(code,message,headers={'Cache-Control':'no-store, private'})
def require(ok,message='Pool payment proof needs review.',code=409):
    if not ok:fail(code,message)
def enabled():return os.getenv('ACCOUNTING_RECEPTION_POOL_PAYMENT_ENABLED')=='true'
def now():return datetime.now(timezone.utc)
def canonical(data):return json.dumps(data,sort_keys=True,separators=(',',':'),ensure_ascii=True,default=lambda o:o.isoformat() if isinstance(o,(date,datetime)) else str(o),allow_nan=False)
def digest(data):return sha256(canonical(data).encode()).hexdigest()

def window(day):
    try:
        raw=json.loads(os.getenv('ACCOUNTING_POOL_CASH_WINDOW_JSON',''),object_pairs_hook=policy._unique_pairs)
        require(set(raw)=={'key','start','end','mapping_revision'})
        require(isinstance(raw['key'],str) and re.fullmatch(r'[a-z][a-z0-9-]{0,24}',raw['key']))
        require(isinstance(raw['mapping_revision'],str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}',raw['mapping_revision']))
        require(all(isinstance(raw[k],str) and re.fullmatch(r'[0-9]{2}:[0-9]{2}',raw[k]) for k in ('start','end')))
        start=datetime.combine(day,time.fromisoformat(raw['start']),MANILA);end=datetime.combine(day,time.fromisoformat(raw['end']),MANILA)
        require(day<=now().astimezone(MANILA).date() and start<end)
        return {'pool_service_date':day,'pool_window_key':day.isoformat()+':'+raw['key'],
                'pool_window_start':start.isoformat(),'pool_window_end':end.isoformat(),'pool_mapping_revision':raw['mapping_revision']}
    except (ValueError,TypeError,KeyError,AttributeError):fail(503,'Pool operating window is not verified.')

POOLFIELDS=('payment_purpose','pool_adults','pool_children','pool_service_date','pool_window_key','pool_window_start','pool_window_end','pool_mapping_revision')
def report_fields(payload,aliases,receipt):
    quantities=(payload.pool_adults,payload.pool_children,payload.pool_service_date)
    if not enabled():
        require(payload.payment_purpose is None and not any(x is not None for x in quantities),'Pool purpose capture is unavailable.',503)
        return {}
    require(bool(aliases),'Verify the five friendly receiving accounts first.',503)
    require(payload.payment_purpose in {'pool','other'},'Choose Pool entrance or Other payment.',422)
    if payload.payment_purpose=='other':
        require(not any(x is not None for x in quantities),'Admission quantities only apply to Pool entrance.',422)
        return {'payment_purpose':'other'}
    require(receipt and not payload.booking_reference and not payload.folio_reference,
            'Use a separate Pool entrance receipt; mixed booking payments need review.',422)
    require(payload.pool_adults is not None and payload.pool_children is not None and payload.pool_adults+payload.pool_children>0 and payload.pool_service_date is not None,
            'Enter paid adults, children and actual pool service date.',422)
    return {'payment_purpose':'pool','pool_adults':payload.pool_adults,'pool_children':payload.pool_children,**window(payload.pool_service_date)}

def report_snapshot(row):
    return {key:getattr(row,key) for key in POOLFIELDS}

def taxonomy(db):
    try:
        m=json.loads(os.getenv('ACCOUNTING_POOL_ONLINE_SOURCE_JSON',''),object_pairs_hook=policy._unique_pairs)
        require(set(m)=={'taxonomy_id','module','category','bucket','item','sources'})
        require(type(m['taxonomy_id']) is int and m['taxonomy_id']>0)
        require(isinstance(m['sources'],list) and len(m['sources'])<=10 and bool(m['sources'])
                and all(v is None or isinstance(v,str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,40}',v) for v in m['sources']))
        node=db.get(TaxonomyNode,m['taxonomy_id'])
        require(node and node.is_active and (node.module_slug,node.category,node.bucket,node.item)==tuple(m[k] for k in ('module','category','bucket','item')))
        return m
    except (ValueError,TypeError,KeyError,AttributeError):fail(503,'Online Pool source mapping is not verified.')

def credit_snapshot(row,values):
    return {'method':row.method,'amount':str(row.amount),'payment_date':row.business_date.isoformat(),
            'credit_date':values['verified_credit_date'].isoformat(),'credit_reference':values['verified_credit_reference'],
            'account_id':values['verified_receiving_account_id'],'account_code':values['verified_receiving_account_code'],
            'credit_key':values['verified_credit_key']}

def canonical_tx(db,row,tx,credit):
    from app.services import reception_payment_observation as service
    mapping=taxonomy(db)
    require(tx and tx.direction=='in' and tx.status in {'posted','approved'} and tx.posted_at and not tx.is_reversed and tx.reversed_from_id is None
            and not any((tx.linked_record_type,tx.linked_record_id,tx.receivable_id,tx.payable_id)))
    require((tx.module,tx.category,tx.subcategory,tx.level3_item)==tuple(mapping[k] for k in ('module','category','bucket','item'))
            and tx.external_source in mapping['sources'],'Existing payment has no exact approved Pool purpose.')
    # Do not rely solely on the original reversal flag; a linked correction
    # on a different date may arrive first. Even an unresolved correction holds
    # the gross-only receipt proof until the canonical ledger is consistent.
    require(db.execute(select(MoneyTransaction.id).where(MoneyTransaction.reversed_from_id==tx.id).limit(1)).scalar_one_or_none() is None,
            'Pool online receipt has linked reversal evidence. Review before closing.')
    ref=credit['credit_reference']
    require(tx.reference_no and service._normalized_ref(tx.reference_no)==service._normalized_ref(ref)
            and tx.financial_account_id==credit['account_id'] and tx.transaction_date==credit['credit_date']
            and (tx.payment_method or '').strip().lower()==row.method and Decimal(str(tx.amount))==row.amount)
    require(not service._reference_candidates(db,(ref,row.issuer_receipt_no),exclude_tx_id=tx.id)
            and not service._other_observation_candidates(db,(ref,row.issuer_receipt_no),row.id),
            'Another source or receipt uses this credit. Hold for review.')
    return digest({'mapping':mapping,'transaction':{k:getattr(tx,k) for k in ('id','financial_account_id','transaction_date','transaction_at','amount','payment_method',
                  'reference_no','module','category','subcategory','level3_item','external_source','external_id','status','is_reversed','reversed_from_id','posted_at','notes',
                  'created_by','approved_by','linked_record_type','linked_record_id','receivable_id','payable_id')}})

DECISION_FIELDS=('pool_verified_adults','pool_verified_children','pool_first_entry_at','pool_original_receipt_no','pool_receipt_photo_mime','pool_receipt_photo_base64')
def prepare(db,row,decision,values,tx=None):
    from app.services import reception_payment_observation as service
    extras=any(getattr(decision,k) is not None for k in DECISION_FIELDS)
    if row.payment_purpose!='pool' or decision.action=='flag':
        require(not extras,'Pool proof is only for an actual Pool payment confirmation.',422)
        return None
    require(enabled(),'Pool payment proof is unavailable.',503)
    evidence = prices.read(db, row)
    reason = prices.hold(evidence)
    if reason:
        fail(409, reason)
    actual=decision.pool_first_entry_at
    require(actual is not None and actual.utcoffset() is not None and actual<=now(),
            'Enter the actual first-entry time from the original admission receipt.',422)
    w=window(row.pool_service_date)
    require(all(getattr(row,k)==v for k,v in w.items()),'Original Pool service window or mapping changed. Hold for review.')
    require(datetime.fromisoformat(w['pool_window_start'])<=actual<datetime.fromisoformat(w['pool_window_end']),
            'Actual first entry must belong to this Pool operating window.')
    require(row.business_date==row.pool_service_date==values['verified_credit_date'],
            'Prepaid, delayed or mixed credits require separate proof.')
    require(decision.pool_verified_adults==row.pool_adults and decision.pool_verified_children==row.pool_children
            and decision.pool_original_receipt_no and service._normalized_ref(decision.pool_original_receipt_no)==service._normalized_ref(row.issuer_receipt_no),
            'Independently check original Pool receipt number and paid adult/child quantities.',422)
    image,image_hash=service._photo(SimpleNamespace(photo_mime=decision.pool_receipt_photo_mime,photo_base64=decision.pool_receipt_photo_base64))
    require(image and image_hash,'Attach the original Pool receipt showing the actual first entry and quantities.',422)
    require(not db.execute(select(CashProof.id).where(CashProof.photo_sha256==image_hash).limit(1)).first(),
            'This admission receipt is already attributed to cash. Hold for review.')
    credit=credit_snapshot(row,values)
    tx_hash=canonical_tx(db,row,tx,credit) if tx else None
    data={'reported':report_snapshot(row),'reported_payload_hash':row.payload_hash,'original_receipt':row.issuer_receipt_no,
          'actor_id':row.actor_id,'staff_id':row.canonical_staff_id,'owner_id':values['reviewer_id'],
          'review_revision':values['revision'],'credit':credit,'actual_first_entry_at':actual.isoformat(),
          'original_receipt_photo_sha256':image_hash,'canonical_transaction_id':tx.id if tx else None,
          'canonical_hash':tx_hash,'verified_at':values['reviewed_at'].isoformat()}
    if evidence:
        data['pool_tariff'] = evidence['snapshot']
    return Proof(observation_id=row.id,owner_id=values['reviewer_id'],review_revision=values['revision'],
                 canonical_transaction_id=tx.id if tx else None,canonical_hash=tx_hash,
                 evidence_json=canonical(data),evidence_hash=digest(data),photo_mime=decision.pool_receipt_photo_mime,
                 photo_sha256=image_hash,photo_bytes=image,verified_at=data['verified_at'])

def _decision_matches(decision,row,reviewer_id):
    return bool(decision and decision.reviewer_id==reviewer_id and decision.credit_amount==row.amount
        and decision.receiving_account_id==row.verified_receiving_account_id and decision.credit_reference==row.verified_credit_reference
        and decision.credit_date==row.verified_credit_date and decision.receiving_account_code==row.verified_receiving_account_code)

def _credit_values(row):
    return {k:getattr(row,k) for k in ('verified_credit_date','verified_credit_reference','verified_receiving_account_id','verified_receiving_account_code','verified_credit_key')}

def verification(db,row):
    if row.payment_purpose!='pool':return None
    if not enabled():return 'held'
    proof=db.execute(select(Proof).where(Proof.observation_id==row.id)).scalar_one_or_none()
    if row.status in {'unconfirmed','discrepancy'}:return 'reported_only'
    if not proof:return 'held'
    try:
        from app.services import reception_payment_observation as service
        link=db.execute(select(Link).where(Link.observation_id==row.id)).scalar_one_or_none()
        data=json.loads(proof.evidence_json)
        require(digest(data)==proof.evidence_hash and sha256(proof.photo_bytes).hexdigest()==proof.photo_sha256)
        require(not db.execute(select(CashProof.id).where(CashProof.photo_sha256==proof.photo_sha256).limit(1)).first(),
                'Admission receipt has conflicting cash evidence. Hold for review.')
        if 'pool_tariff' in data:
            evidence = prices.read(db, row)
            require(evidence and evidence['snapshot'] == data['pool_tariff'] and not prices.hold(evidence))
        reported=json.loads(canonical(report_snapshot(row)))
        require(data['reported']==reported and data['reported_payload_hash']==row.payload_hash and data['owner_id']==proof.owner_id
                and data['review_revision']==proof.review_revision and data['actor_id']==row.actor_id
                and data['staff_id']==row.canonical_staff_id and data['original_receipt']==row.issuer_receipt_no
                and data['original_receipt_photo_sha256']==proof.photo_sha256 and proof.owner_id!=row.actor_id)
        require(all(getattr(row,k)==v for k,v in window(row.pool_service_date).items()))
        actual=datetime.fromisoformat(data['actual_first_entry_at']);reviewed=datetime.fromisoformat(data['verified_at'])
        require(actual.utcoffset() is not None and reviewed.utcoffset() is not None and actual<=reviewed<=now()
                and datetime.fromisoformat(row.pool_window_start)<=actual<datetime.fromisoformat(row.pool_window_end)
                and row.business_date==row.pool_service_date==row.verified_credit_date and data['verified_at']==proof.verified_at)
        credit=credit_snapshot(row,_credit_values(row));require(credit==data['credit'])
        destination=service._destinations(db).get(credit['account_id'])
        require(destination and destination['code']==credit['account_code'] and destination['method']==row.method)
        decision=db.execute(select(ReceptionPaymentDecision).where(ReceptionPaymentDecision.observation_id==row.id,
                   ReceptionPaymentDecision.revision==proof.review_revision)).scalar_one_or_none()
        require(_decision_matches(decision,row,proof.owner_id))
        if link is None:
            require(row.reviewer_id==proof.owner_id and row.revision==proof.review_revision)
            if row.status=='received_pending_posting':
                require(decision.action=='confirm_online_credit' and row.existing_transaction_id is None
                        and proof.canonical_transaction_id is None and proof.canonical_hash is None
                        and decision.existing_transaction_id is None and data['canonical_transaction_id'] is None)
                return 'received_pending_canonical'
            require(row.status=='linked_existing' and decision.action=='link_existing' and row.existing_transaction_id is not None)
            require(row.existing_transaction_id==proof.canonical_transaction_id==decision.existing_transaction_id==data['canonical_transaction_id'])
            require(canonical_tx(db,row,db.get(MoneyTransaction,row.existing_transaction_id),credit)==proof.canonical_hash==data['canonical_hash'])
            return 'verified_linked'
        # The original confirmation and photo are immutable. A later distinct
        # append-only link is the only accepted transition from pending credit.
        require(decision.action=='confirm_online_credit' and decision.existing_transaction_id is None
                and proof.canonical_transaction_id is None and proof.canonical_hash is None
                and data['canonical_transaction_id'] is None and data['canonical_hash'] is None)
        info=json.loads(link.evidence_json)
        require(digest(info)==link.evidence_hash and link.first_entry_evidence_id==proof.id
                and info['first_entry_evidence_hash']==proof.evidence_hash and info['first_entry_evidence_id']==proof.id
                and info['credit']==credit and info['observation_id']==row.id and info['owner_id']==link.owner_id==row.reviewer_id
                and link.owner_id!=row.actor_id and info['review_revision']==link.review_revision==row.revision==proof.review_revision+1
                and info['request_key']==link.request_key and info['linked_at']==link.linked_at
                and reviewed<=datetime.fromisoformat(link.linked_at)<=now()
                and row.status=='linked_existing' and row.existing_transaction_id==link.canonical_transaction_id==info['transaction_id'])
        later=db.execute(select(ReceptionPaymentDecision).where(ReceptionPaymentDecision.observation_id==row.id,
                ReceptionPaymentDecision.revision==link.review_revision)).scalar_one_or_none()
        require(_decision_matches(later,row,link.owner_id) and later.action=='link_pool_canonical'
                and later.existing_transaction_id==link.canonical_transaction_id and later.reason==info['reason'])
        require(canonical_tx(db,row,db.get(MoneyTransaction,row.existing_transaction_id),credit)==link.canonical_hash==info['canonical_hash'])
        return 'verified_linked'
    except (HTTPException,ValueError,TypeError,AttributeError,KeyError,ArithmeticError):return 'held'


def later_link_enabled():
    return enabled() and os.getenv('ACCOUNTING_POOL_ONLINE_LATER_LINK_ENABLED')=='true'


class LinkInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    request_key:UUID
    expected_revision:int=Field(gt=0,strict=True)
    existing_transaction_id:int=Field(gt=0,strict=True)
    reason:str=Field(min_length=1,max_length=2000)


def link_posted_pool(db,user_id,observation_id,payload):
    from app.services import reception_payment_observation as service
    owner_id=policy.reviewer_actor(db,service.require_payment_scope(db),user_id)
    require(later_link_enabled(),'Pool posted-payment linking unavailable.',404)
    row=db.execute(select(Observation).where(Observation.id==observation_id).with_for_update().execution_options(populate_existing=True)).scalar_one_or_none()
    if row is None:fail(404,'Payment evidence not found.')
    require(row.payment_purpose=='pool' and row.actor_id!=owner_id,'Independent Pool review is required.',403)
    reason=service._clean(payload.reason)
    require(reason,'Enter independent canonical link evidence.',422)
    prior=db.execute(select(Link).where(Link.owner_id==owner_id,Link.request_key==str(payload.request_key))).scalar_one_or_none()
    if prior:
        info=json.loads(prior.evidence_json)
        require(prior.observation_id==row.id and prior.review_revision==payload.expected_revision+1
                and prior.canonical_transaction_id==payload.existing_transaction_id and info['reason']==reason
                and verification(db,row)=='verified_linked','Link retry changed or source requires review.')
        return {**service._serialize(row,owner=True),'pool_evidence_status':'verified_linked'}
    require(row.status=='received_pending_posting' and row.revision==payload.expected_revision and row.existing_transaction_id is None,
            'Payment is already linked or changed. Refresh before continuing.')
    require(verification(db,row)=='received_pending_canonical','Original Pool credit or first-entry proof requires review.')
    proof=db.execute(select(Proof).where(Proof.observation_id==row.id)).scalar_one()
    credit=credit_snapshot(row,_credit_values(row))
    dest=service._destinations(db,lock=True).get(credit['account_id'])
    require(dest and dest['code']==credit['account_code'] and dest['method']==row.method)
    tx=db.get(MoneyTransaction,payload.existing_transaction_id)
    tx_hash=canonical_tx(db,row,tx,credit)
    when=now();revision=row.revision+1
    info={'observation_id':row.id,'first_entry_evidence_id':proof.id,'first_entry_evidence_hash':proof.evidence_hash,
          'credit':credit,'owner_id':owner_id,'review_revision':revision,'transaction_id':tx.id,
          'canonical_hash':tx_hash,'request_key':str(payload.request_key),'reason':reason,'linked_at':when.isoformat()}
    try:
        count=db.execute(update(Observation).where(Observation.id==row.id,Observation.revision==payload.expected_revision,
            Observation.status=='received_pending_posting',Observation.existing_transaction_id.is_(None)).values(
            status='linked_existing',existing_transaction_id=tx.id,reviewer_id=owner_id,reviewed_at=when,
            review_reason=reason,revision=revision)).rowcount
        if count!=1:db.rollback();fail(409,'Payment evidence changed. Refresh.')
        db.add(ReceptionPaymentDecision(observation_id=row.id,revision=revision,reviewer_id=owner_id,
            action='link_pool_canonical',reason=reason,credit_date=row.verified_credit_date,credit_reference=row.verified_credit_reference,
            receiving_account_id=row.verified_receiving_account_id,receiving_account_code=row.verified_receiving_account_code,
            credit_amount=row.amount,existing_transaction_id=tx.id))
        db.add(Link(observation_id=row.id,first_entry_evidence_id=proof.id,canonical_transaction_id=tx.id,
            owner_id=owner_id,review_revision=revision,request_key=str(payload.request_key),canonical_hash=tx_hash,
            evidence_json=canonical(info),evidence_hash=digest(info),linked_at=info['linked_at']))
        db.commit()
    except IntegrityError:
        db.rollback();fail(409,'Canonical credit or receipt is already linked. Refresh.')
    db.refresh(row)
    return {**service._serialize(row,owner=True),'pool_evidence_status':verification(db,row)}


def owner_report(db,user_id,day):
    from app.services import reception_payment_observation as service
    policy.reviewer_actor(db,service.require_payment_scope(db),user_id)
    require(enabled(),'Pool payment purpose unavailable.',404)
    rows=db.execute(select(Observation).where(Observation.payment_purpose=='pool',Observation.pool_service_date==day).order_by(Observation.id).limit(1001)).scalars().all()
    require(len(rows)<=1000,'Too many pool observations to review.')
    unknown=db.execute(select(func.count()).select_from(Observation).where(Observation.business_date==day,Observation.payment_purpose.is_(None))).scalar_one()
    methods={}
    for method in ('gcash','bank_transfer'):
        reported=[r for r in rows if r.method==method]
        verified=[r for r in reported if verification(db,r)=='verified_linked']
        methods[method]={'reported_receipts':len(reported),'reported_adults':sum(r.pool_adults for r in reported),
          'reported_children':sum(r.pool_children for r in reported),'reported_centavos':sum(int(r.amount*100) for r in reported),
          'verified_receipts':len(verified) if verified else None,'verified_adults':sum(r.pool_adults for r in verified) if verified else None,
          'verified_children':sum(r.pool_children for r in verified) if verified else None,'verified_centavos':sum(int(r.amount*100) for r in verified) if verified else None,
          'held_receipts':len(reported)-len(verified)}
    return {'service_date':day.isoformat(),'methods':methods,'unclassified_legacy_observations':unknown,'complete':False,
            'status':'Reported and individually verified online receipts only; full pool day reconciliation held.'}
