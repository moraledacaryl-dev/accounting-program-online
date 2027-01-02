"""Reception payment observations: independent evidence, never a money writer."""
import base64
import binascii
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core.business_clock import business_today
from app.models.entities import (
    BookingFolioLine, EventPayment, IntegrationReviewItem, ExternalEmployeeReference,
    MoneyTransaction, Record, RecordSettlement, AccountTransfer, FinancialAccount,
)
from app.models.reception_payment import ReceptionPaymentObservation as Observation, ReceptionPaymentDecision
from app.services import reception_daily_scope as policy
from app.services import pool_online_purpose as pool, pool_online_tariff as prices
from app.services.attachment_security_service import inspect_attachment_content, scan_quarantined_file

MAX_IMAGE = 2 * 1024 * 1024
ONLINE_METHODS = {'bank_transfer', 'gcash'}
# Approved display labels only. Actual FinancialAccount IDs/codes are configured
# separately, verified against _destinations, and never returned to staff.
FRIENDLY_DESTINATIONS = {'owner_gcash':('Owner GCash','gcash'), 'dad_gcash':("Dad's GCash",'gcash'),
    'owner_bpi':('Owner BPI','bank_transfer'), 'metrobank':('Metrobank','bank_transfer'), 'pnb':('PNB','bank_transfer')}
STATUSES = ('unconfirmed', 'discrepancy', 'received_pending_posting', 'linked_existing')


class PaymentInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_key: UUID
    payment_date: date
    method: Literal['cash', 'bank_transfer', 'gcash']
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    source: Literal['manual', 'pos', 'beds24', 'inventory', 'accounting'] = 'manual'
    issuer_receipt_no: str | None = Field(default=None, max_length=120)
    reported_destination_key: str | None = Field(default=None, max_length=40)
    online_reference: str | None = Field(default=None, max_length=120)
    missing_reference_reason: str | None = Field(default=None, max_length=1000)
    booking_reference: str | None = Field(default=None, max_length=120)
    folio_reference: str | None = Field(default=None, max_length=120)
    note: str | None = Field(default=None, max_length=1000)
    photo_mime: Literal['image/jpeg', 'image/png'] | None = None
    photo_base64: str | None = Field(default=None, max_length=((MAX_IMAGE + 2)//3)*4)
    payment_purpose: Literal['pool','other'] | None = None
    pool_adults: int | None = Field(default=None,ge=0,le=1000,strict=True)
    pool_children: int | None = Field(default=None,ge=0,le=1000,strict=True)
    pool_service_date: date | None = None
    tariff_revision: int | None = Field(default=None, strict=True, gt=0)
    tariff_exception: Literal['discount','exception'] | None = None


class DecisionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: int = Field(gt=0)
    action: Literal['confirm_online_credit', 'flag', 'link_existing']
    reason: str = Field(min_length=1, max_length=2000)
    credit_date: date | None = None
    credit_amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    credit_reference: str | None = Field(default=None, max_length=120)
    receiving_account_id: int | None = Field(default=None, gt=0)
    existing_transaction_id: int | None = Field(default=None, gt=0)
    destination_correction_acknowledged: bool = False
    pool_verified_adults: int | None = Field(default=None,ge=0,le=1000,strict=True)
    pool_verified_children: int | None = Field(default=None,ge=0,le=1000,strict=True)
    pool_first_entry_at: datetime | None = None
    pool_original_receipt_no: str | None = Field(default=None,max_length=120)
    pool_receipt_photo_mime: Literal['image/jpeg','image/png'] | None = None
    pool_receipt_photo_base64: str | None = Field(default=None,max_length=((MAX_IMAGE+2)//3)*4)


def _destinations(db,*,lock=False):
    """Exact owner-configured online accounts, deliberately no balance fields."""
    try:
        raw=os.getenv('ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON','')
        if not 1<=len(raw)<=4096:
            raise ValueError()
        configured=json.loads(raw,object_pairs_hook=policy._unique_pairs)
        if not isinstance(configured,dict) or not 1<=len(configured)<=20:
            raise ValueError()
        mapping={policy._identifier(k):v for k,v in configured.items()}
        if not all(isinstance(v,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}',v) for v in mapping.values()):
            raise ValueError()
    except (ValueError,TypeError,OverflowError,HTTPException):
        raise HTTPException(503,'Reception payment evidence unavailable.') from None
    q=select(FinancialAccount.id,FinancialAccount.code,FinancialAccount.name,
        FinancialAccount.account_type,FinancialAccount.subtype,FinancialAccount.currency,
        FinancialAccount.is_active,FinancialAccount.requires_physical_count
    ).where(FinancialAccount.id.in_(mapping)).order_by(FinancialAccount.id)
    rows=db.execute(q.with_for_update() if lock else q).all()
    if len(rows)!=len(mapping):
        raise HTTPException(503,'Reception payment evidence unavailable.')
    result={}
    for row in rows:
        method='bank_transfer' if row.account_type=='bank' else 'gcash' if row.account_type=='ewallet' and (row.subtype or '').lower()=='gcash' else None
        if row.code!=mapping[row.id] or not row.is_active or row.currency!='PHP' or row.requires_physical_count or not method:
            raise HTTPException(503,'Reception payment evidence unavailable.')
        result[row.id]=dict(id=row.id,code=row.code,name=row.name,method=method)
    return result


def _reported_destinations(db, destinations=None):
    # Optional source-stage switch; rollout of the new labelled staff workflow
    # requires all five exact, independently verified distinct account mappings.
    raw=os.getenv('ACCOUNTING_RECEPTION_PAYMENT_REPORTED_DESTINATIONS_JSON','')
    if not raw:
        return {}
    try:
        if len(raw)>4096:
            raise ValueError()
        mapping=json.loads(raw,object_pairs_hook=policy._unique_pairs)
        if not isinstance(mapping,dict) or set(mapping)!=set(FRIENDLY_DESTINATIONS):
            raise ValueError()
        verified=destinations if destinations is not None else _destinations(db)
        out={}
        for key,value in mapping.items():
            if not isinstance(value,dict) or set(value)!={'id','code'} or type(value['id']) is not int:
                raise ValueError()
            actual=verified.get(value['id'])
            label,method=FRIENDLY_DESTINATIONS[key]
            if not actual or actual['code']!=value['code'] or actual['method']!=method:
                raise ValueError()
            out[key]=dict(key=key,label=label,method=method,id=actual['id'],code=actual['code'])
        if len({item['id'] for item in out.values()})!=len(out):
            raise ValueError()
        return out
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        raise HTTPException(503,'Reception destination selection is not verified.') from None


def staff_destinations(db,user_id):
    scope=require_payment_scope(db)
    policy.staff_actor(db,scope,user_id)
    options=_reported_destinations(db)
    result=dict(required=bool(options),destinations=[dict(key=x['key'],label=x['label'],method=x['method']) for x in options.values()])
    if pool.enabled():
        if not options: raise HTTPException(503,'Verify the five friendly receiving accounts first.')
        result['pool_purpose_enabled']=True
        if prices.enabled():
            try:
                _, day, price = prices.current(db)
                result['pool_tariff'] = dict(day=day, current=price)
            except HTTPException:
                # A missing Pool mapping must not disable unrelated online receipts.
                result['pool_tariff'] = dict(unavailable=True)
    return result


def owner_destinations(db,user_id):
    scope=require_payment_scope(db)
    policy.reviewer_actor(db,scope,user_id)
    actual=_destinations(db)
    aliases={x['id']:x['label'] for x in _reported_destinations(db,actual).values()}
    return [dict(x,friendly_label=aliases[x['id']]) if x['id'] in aliases else x for x in actual.values()]


def require_payment_scope(db):
    if os.getenv('ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED', '').lower() != 'true':
        raise HTTPException(404, 'Reception payment evidence unavailable.')
    scope=policy.require_scope(db)
    actual=_destinations(db)
    _reported_destinations(db,actual)
    return scope


def _clean(value):
    return value.strip() or None if value is not None else None


def _ref(value):
    value = _clean(value)
    if value and (not re.fullmatch(r'[A-Za-z0-9#][A-Za-z0-9 #._:/-]{0,119}', value)):
        raise HTTPException(422, 'Enter the actual receipt or payment reference as shown.')
    if value and not _normalized_ref(value):
        raise HTTPException(422,'Enter the actual reference.')
    return value


def _key(*pieces):
    return hashlib.sha256(json.dumps(pieces, separators=(',', ':')).encode()).hexdigest()


def _normalized_ref(value):
    return re.sub(r'[^A-Za-z0-9]','',value).upper() if value else None


def _credit_key(ref):
    # Conservative cross-provider identity. Identical short refs can be real but
    # require separate owner investigation; never auto-confirm them twice.
    return _key('verified_credit',_normalized_ref(ref))


def _reference_key(kind, day, method, ref):
    return _key(kind, day.isoformat(), method, _normalized_ref(ref)) if ref else None


def _validate_date(day):
    if day > date.fromisoformat(business_today()):
        raise HTTPException(422, 'Payment or credit date cannot be in the future.')


def _photo(payload):
    if not payload.photo_base64 and not payload.photo_mime:
        return None, None
    if not payload.photo_base64 or not payload.photo_mime:
        raise HTTPException(422, 'Provide a JPEG or PNG receipt photo.')
    try:
        data = base64.b64decode(payload.photo_base64, validate=True)
        if not data or len(data) > MAX_IMAGE:
            raise ValueError('Image size')
        inspection = inspect_attachment_content(
            'receipt.jpg' if payload.photo_mime == 'image/jpeg' else 'receipt.png',
            data, payload.photo_mime)
    except (ValueError, binascii.Error):
        raise HTTPException(422, 'Receipt photo is invalid, mismatched or exceeds 2 MiB.') from None
    # Reuse production's mandatory malware scanner. Never expose a public upload path.
    with tempfile.TemporaryDirectory(prefix='receipt-scan-') as folder:
        path = Path(folder) / ('receipt' + inspection.extension)
        path.write_bytes(data)
        scan_quarantined_file(path)
    return data, hashlib.sha256(data).hexdigest()


def _normalized_column(col):
    for separator in (' ','#','.','_',';',':','/','-'):
        col=func.replace(col,separator,'')
    return func.upper(col)


def _reference_candidates(db, refs, exclude_tx_id=None):
    """Conservative holds, never automatic payment matching (no amount criterion)."""
    refs = {v.casefold() for v in refs if v}
    normalized={_normalized_ref(v) for v in refs}
    if not refs:
        return False
    for model, col in (
        (MoneyTransaction, MoneyTransaction.reference_no),
        (AccountTransfer, AccountTransfer.reference_no),
        (Record, Record.document_ref),
        (RecordSettlement, RecordSettlement.reference_no),
        (EventPayment, EventPayment.reference_no),
        (BookingFolioLine, BookingFolioLine.reference_no),
        (IntegrationReviewItem, IntegrationReviewItem.source_event_id),
        (IntegrationReviewItem, IntegrationReviewItem.source_entity_id),
    ):
        q=select(model.id).where(_normalized_column(col).in_(normalized))
        if model is MoneyTransaction and exclude_tx_id is not None:q=q.where(MoneyTransaction.id!=exclude_tx_id)
        if db.execute(q.limit(1)).first():
            return True
    # Exact quoted values can occur in source payloads before a ledger record exists.
    # False-positive holds are acceptable; this does not inspect or expose payloads.
    for ref in refs:
        if db.execute(select(IntegrationReviewItem.id).where(
            func.lower(IntegrationReviewItem.payload_json).contains(json.dumps(ref), autoescape=True)
        ).limit(1)).first():
            return True
    return False


def _other_observation_candidates(db, refs, exclude_id=None):
    refs = {_normalized_ref(v) for v in refs if v}
    if not refs:
        return False
    q = select(Observation.id).where(or_(
        Observation.normalized_online_reference.in_(refs),
        Observation.normalized_receipt_no.in_(refs),
        Observation.normalized_credit_reference.in_(refs),
    ))
    if exclude_id is not None:
        q = q.where(Observation.id != exclude_id)
    return bool(db.execute(q.limit(1)).first())


def _serialize(row, *, owner=False):
    result = dict(id=row.id, payment_date=row.business_date.isoformat(), method=row.method,
                  amount=str(row.amount), issuer_receipt_no=row.issuer_receipt_no,
                  online_reference=row.online_reference, missing_reference_reason=row.missing_reference_reason,
                  booking_reference=row.booking_reference, folio_reference=row.folio_reference, note=row.note,
                  has_photo=bool(row.photo_sha256), status=row.status, revision=row.revision,
                  created_at=row.created_at.isoformat())
    if row.reported_destination_label:
        result['reported_destination_label']=row.reported_destination_label
    if row.payment_purpose is not None:
        result.update(payment_purpose=row.payment_purpose)
        if row.payment_purpose=='pool':
            result.update(pool_adults=row.pool_adults,pool_children=row.pool_children,pool_service_date=row.pool_service_date.isoformat(),
                          pool_window_key=row.pool_window_key,pool_window_start=row.pool_window_start,pool_window_end=row.pool_window_end,
                          pool_evidence_status='reported_only' if row.status in {'unconfirmed','discrepancy'} else 'review_required')
    if owner:
        result.update(reported_destination_account_id=row.reported_destination_account_id,
                      reported_destination_account_code=row.reported_destination_account_code,
                      actor_id=row.actor_id, canonical_staff_id=row.canonical_staff_id, actor_display_name=row.actor_display_name,
                      has_candidate_duplicate=row.has_candidate_duplicate, reviewer_id=row.reviewer_id,
                      reviewed_at=row.reviewed_at.isoformat() if row.reviewed_at else None,
                      review_reason=row.review_reason,
                      verified_credit_date=row.verified_credit_date.isoformat() if row.verified_credit_date else None,
                      verified_credit_reference=row.verified_credit_reference,
                      receiving_account_id=row.verified_receiving_account_id,receiving_account_code=row.verified_receiving_account_code,
                      existing_transaction_id=row.existing_transaction_id)
    return result


def submit_observation(db, user_id, payload):
    scope = require_payment_scope(db)
    staff_id = policy.staff_actor(db, scope, user_id)
    names=db.execute(select(ExternalEmployeeReference.display_name).where(
        ExternalEmployeeReference.external_source==policy.STAFF_SOURCE,
        ExternalEmployeeReference.source_staff_id==staff_id,
        ExternalEmployeeReference.active.is_(True))).scalars().all()
    if len(names)!=1 or not isinstance(names[0],str) or not names[0].strip():
        raise HTTPException(403,'Canonical Reception identity name unavailable.')
    actor_name=names[0].strip()
    if payload.source != 'manual':
        raise HTTPException(409, 'Use the original payment in its source app; do not enter it twice.')
    if payload.method not in ONLINE_METHODS:
        raise HTTPException(409, 'Cash capture is held until drawer custody, count and independent review are verified.')
    destinations=_destinations(db)
    if not any(x['method']==payload.method for x in destinations.values()):
        raise HTTPException(503,'This online payment method is unavailable for review.')
    aliases=_reported_destinations(db,destinations)
    reported=aliases.get(payload.reported_destination_key) if payload.reported_destination_key else None
    if aliases and (not reported or reported['method']!=payload.method):
        raise HTTPException(422,'Choose the reported receiving account for this payment method.')
    if not aliases and payload.reported_destination_key:
        raise HTTPException(503,'Reception destination selection is not verified.')
    _validate_date(payload.payment_date)
    online, receipt = _ref(payload.online_reference), _ref(payload.issuer_receipt_no)
    purpose=pool.report_fields(payload,aliases,receipt)
    missing_reason = _clean(payload.missing_reference_reason)
    photo, photo_sha = _photo(payload)
    if not online and (not missing_reason or not photo):
        raise HTTPException(422, 'If the online reference is missing, provide a photo and explain why.')
    request_key = str(payload.request_key)
    canonical = dict(payment_date=payload.payment_date.isoformat(), method=payload.method,
                     amount=format(payload.amount, '.2f'), online_reference=online,
                     receipt=receipt, missing_reason=missing_reason, booking_reference=_clean(payload.booking_reference),
                     folio_reference=_clean(payload.folio_reference), note=_clean(payload.note), photo_sha=photo_sha)
    if reported:
        canonical['reported_destination']={k:reported[k] for k in ('key','label','id','code')}
    if purpose:canonical['purpose']=json.loads(pool.canonical(purpose))
    base_hash = _key(canonical)
    def prior():
        return db.execute(select(Observation).where(
            Observation.actor_id == user_id, Observation.request_key == request_key)).scalar_one_or_none()
    existing = prior()
    if existing:
        if existing.canonical_staff_id == staff_id and prices.replay(db, existing, payload, base_hash):
            return _serialize(existing)
        raise HTTPException(409, 'This submission key belongs to different evidence. Do not retry it.')
    evidence = prices.capture(db, payload)
    fingerprint = prices.fingerprint(base_hash, evidence, user_id, staff_id, request_key)
    online_key = _reference_key('online', payload.payment_date, payload.method, online)
    # Receipt numbering may be issuer-specific; treat same date/reference as ambiguous across methods.
    receipt_key = _reference_key('receipt', payload.payment_date, 'receipt', receipt)
    duplicate = (_reference_candidates(db, (online, receipt)) or
                 _other_observation_candidates(db, (online, receipt)))
    row = Observation(actor_id=user_id, canonical_staff_id=staff_id, actor_display_name=actor_name, request_key=request_key,
                      payload_hash=fingerprint, business_date=payload.payment_date, method=payload.method,
                      reported_destination_key=reported['key'] if reported else None,
                      reported_destination_label=reported['label'] if reported else None,
                      reported_destination_account_id=reported['id'] if reported else None,
                      reported_destination_account_code=reported['code'] if reported else None,
                      amount=payload.amount, issuer_receipt_no=receipt, online_reference=online,
                      online_key=online_key, receipt_key=receipt_key,
                      normalized_online_reference=_normalized_ref(online),normalized_receipt_no=_normalized_ref(receipt),
                      missing_reference_reason=missing_reason, booking_reference=_clean(payload.booking_reference),
                      folio_reference=_clean(payload.folio_reference), note=_clean(payload.note), photo_mime=payload.photo_mime if photo else None,
                      photo_sha256=photo_sha, photo_bytes=photo,
                      status='discrepancy' if duplicate or prices.hold(evidence) else 'unconfirmed', has_candidate_duplicate=duplicate, revision=1, **purpose)
    db.add(row)
    try:
        if evidence:
            prices.attach(db, row, evidence)
        db.commit()
    except IntegrityError:
        db.rollback()
        previous = prior()
        if previous and previous.payload_hash == fingerprint and previous.canonical_staff_id == staff_id:
            return _serialize(previous)
        raise HTTPException(409, 'Possible duplicate payment evidence. Ask the owner to review the existing entry.') from None
    db.refresh(row)
    return _serialize(row)


def list_observations(db, user_id, *, owner=False, status=None, method=None, start=None, end=None, offset=0, limit=50):
    scope = require_payment_scope(db)
    query = select(Observation)
    if owner:
        policy.reviewer_actor(db, scope, user_id)
    else:
        staff_id = policy.staff_actor(db, scope, user_id)
        query = query.where(Observation.actor_id == user_id, Observation.canonical_staff_id == staff_id)
    if status:
        query = query.where(Observation.status == status)
    if method:
        query = query.where(Observation.method == method)
    if start:
        query = query.where(Observation.business_date >= start)
    if end:
        query = query.where(Observation.business_date <= end)
    return [_serialize(row, owner=owner) for row in db.execute(
        query.order_by(Observation.business_date.desc(), Observation.id.desc()).offset(offset).limit(limit)).scalars()]


def _credit_fields(db,row, decision):
    ref = _ref(decision.credit_reference)
    if not ref or not decision.credit_date or decision.credit_amount != row.amount:
        raise HTTPException(422, 'Enter the independently verified bank/e-wallet credit reference, date and exact amount.')
    _validate_date(decision.credit_date)
    if row.online_reference and _normalized_ref(row.online_reference) != _normalized_ref(ref):
        raise HTTPException(409, 'Verified credit reference differs from the reported reference. Flag for review.')
    destination=_destinations(db,lock=True).get(decision.receiving_account_id)
    if not destination or destination['method']!=row.method:
        raise HTTPException(422,'Choose an eligible receiving account for this payment method.')
    mismatch=row.reported_destination_account_id is not None and (
        row.reported_destination_account_id!=destination['id'] or row.reported_destination_account_code!=destination['code'])
    if mismatch and not decision.destination_correction_acknowledged:
        raise HTTPException(409,'Reported receiving account differs. Acknowledge the independently verified correction.')
    return ref,destination,mismatch


def review_observation(db, user_id, observation_id, decision):
    scope = require_payment_scope(db)
    reviewer_id = policy.reviewer_actor(db, scope, user_id)
    row = db.execute(select(Observation).where(Observation.id == observation_id).with_for_update()).scalar_one_or_none()
    if not row:
        raise HTTPException(404, 'Payment evidence not found.')
    if row.actor_id == reviewer_id:
        raise HTTPException(403, 'The person who submitted cannot confirm their own payment.')
    if row.revision != decision.expected_revision or row.status in {'received_pending_posting','linked_existing'}:
        raise HTTPException(409, 'Evidence is already reviewed or changed. Refresh before continuing.')
    reason = _clean(decision.reason)
    if not reason:
        raise HTTPException(422, 'Enter the reason or independent credit evidence.')
    values = dict(reviewer_id=reviewer_id, reviewed_at=datetime.now(timezone.utc), review_reason=reason,
                  revision=row.revision+1)
    pool_tx=None
    if decision.action == 'flag':
        values['status'] = 'discrepancy'
        if decision.existing_transaction_id or decision.credit_reference or decision.credit_date or decision.credit_amount or decision.receiving_account_id or decision.destination_correction_acknowledged:
            raise HTTPException(422, 'A discrepancy flag does not confirm or link funds.')
    elif decision.action == 'confirm_online_credit':
        if decision.existing_transaction_id:
            raise HTTPException(422, 'Use Link existing payment, not confirmation, for an existing transaction.')
        ref,destination,mismatch = _credit_fields(db,row, decision)
        if mismatch:
            reason += ' [Owner independently corrected reported receiving account.]'
            values['review_reason']=reason
        if (_reference_candidates(db, (ref, row.issuer_receipt_no)) or
                _other_observation_candidates(db, (ref, row.issuer_receipt_no), row.id)):
            raise HTTPException(409, 'Possible existing source payment. Do not confirm twice; review or link the original.')
        key = _credit_key(ref)
        values.update(status='received_pending_posting', verified_credit_date=decision.credit_date,
                      verified_credit_reference=ref, normalized_credit_reference=_normalized_ref(ref), verified_credit_key=key,
                      verified_receiving_account_id=destination['id'],verified_receiving_account_code=destination['code'])
    elif decision.action == 'link_existing':
        ref,destination,mismatch = _credit_fields(db,row, decision)
        if mismatch:
            reason += ' [Owner independently corrected reported receiving account.]'
            values['review_reason']=reason
        tx = db.get(MoneyTransaction, decision.existing_transaction_id) if decision.existing_transaction_id else None
        if not tx or tx.direction != 'in' or tx.status not in {'posted','approved'} or tx.is_reversed:
            raise HTTPException(422, 'Select an existing, unreversed incoming payment.')
        if (not tx.reference_no or _normalized_ref(tx.reference_no) != _normalized_ref(ref)
                or tx.financial_account_id != destination['id']
                or tx.transaction_date != decision.credit_date.isoformat()
                or (tx.payment_method or '').strip().lower() != row.method
                or Decimal(str(tx.amount)) != row.amount):
            raise HTTPException(409, 'Existing payment does not match the verified reference, date, method and amount.')
        # The selected transaction must be the unique canonical money record.
        # Related booking/folio documents may legitimately carry this receipt
        # reference; do not reject them merely for sharing the original credit.
        # A second ledger entry or another submitted observation, however,
        # defeats the exact-match proof and must not become a verified link.
        refs={_normalized_ref(value) for value in (ref,row.issuer_receipt_no) if value}
        if (db.execute(select(MoneyTransaction.id).where(MoneyTransaction.id!=tx.id,
                _normalized_column(MoneyTransaction.reference_no).in_(refs)).limit(1)).first()
                or _other_observation_candidates(db,(ref,row.issuer_receipt_no),row.id)):
            raise HTTPException(409, 'Another ledger entry or observation uses this payment reference. Review the original before linking.')
        pool_tx=tx
        values.update(status='linked_existing', existing_transaction_id=tx.id,
                      verified_credit_date=decision.credit_date, verified_credit_reference=ref,
                      normalized_credit_reference=_normalized_ref(ref),verified_credit_key=_credit_key(ref),
                      verified_receiving_account_id=destination['id'],verified_receiving_account_code=destination['code'])
    else:
        raise HTTPException(422, 'Unknown review action.')
    pool_proof=pool.prepare(db,row,decision,values,pool_tx)
    # Conditional UPDATE also protects SQLite tests; PostgreSQL row lock serializes decisions.
    try:
        count = db.execute(update(Observation).where(
            Observation.id == observation_id, Observation.revision == row.revision,
            Observation.status.in_(['unconfirmed','discrepancy'])).values(**values)).rowcount
        if count != 1:
            db.rollback()
            raise HTTPException(409, 'Payment evidence changed. Refresh before reviewing.')
        db.add(ReceptionPaymentDecision(observation_id=row.id,revision=values['revision'],
            reviewer_id=reviewer_id,action=decision.action,reason=reason,
            credit_date=values.get('verified_credit_date'),credit_reference=values.get('verified_credit_reference'),
            receiving_account_id=values.get('verified_receiving_account_id'),receiving_account_code=values.get('verified_receiving_account_code'),
            credit_amount=decision.credit_amount if decision.action != 'flag' else None,
            existing_transaction_id=values.get('existing_transaction_id')))
        if pool_proof is not None:db.add(pool_proof)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, 'That bank credit or source payment is already linked to other evidence.') from None
    db.refresh(row)
    return _serialize(row, owner=True)


def photo_for_actor(db, user_id, observation_id, *, owner=False):
    scope = require_payment_scope(db)
    if owner:
        policy.reviewer_actor(db, scope, user_id)
        row = db.get(Observation, observation_id)
    else:
        staff_id = policy.staff_actor(db, scope, user_id)
        row = db.execute(select(Observation).where(
            Observation.id == observation_id, Observation.actor_id == user_id,
            Observation.canonical_staff_id == staff_id)).scalar_one_or_none()
    if not row or not row.photo_mime or not row.photo_bytes:
        raise HTTPException(404, 'Receipt photo unavailable.')
    return row.photo_bytes, row.photo_mime


def owner_detail(db,user_id,observation_id):
    scope=require_payment_scope(db)
    policy.reviewer_actor(db,scope,user_id)
    row=db.get(Observation,observation_id)
    if not row:
        raise HTTPException(404,'Payment evidence not found.')
    result=_serialize(row,owner=True)
    if row.payment_purpose=='pool':
        result['pool_evidence_status']=pool.verification(db,row)
        try:
            evidence = prices.read(db, row)
            if evidence:
                result['pool_tariff'] = evidence['snapshot']
                result['pool_price_hold'] = prices.hold(evidence)
        except HTTPException:
            result['pool_price_hold'] = prices.HOLD
            result['pool_evidence_status'] = 'held'
        result['pool_later_link_available']=pool.later_link_enabled() and result['pool_evidence_status']=='received_pending_canonical'
    history=db.execute(select(ReceptionPaymentDecision).where(
        ReceptionPaymentDecision.observation_id==row.id).order_by(ReceptionPaymentDecision.revision)).scalars()
    refs={_normalized_ref(x) for x in (row.online_reference,row.verified_credit_reference) if x}
    candidates=db.execute(select(MoneyTransaction).where(
        MoneyTransaction.direction=='in',_normalized_column(MoneyTransaction.reference_no).in_(refs))
        .order_by(MoneyTransaction.id.desc()).limit(25)).scalars() if refs else []
    result['existing_payment_candidates']=[dict(id=x.id,reference=x.reference_no,payment_date=x.transaction_date,
        amount=str(x.amount),method=x.payment_method,status=x.status,source=x.external_source) for x in candidates]
    result['review_history']=[dict(revision=x.revision,reviewer_id=x.reviewer_id,action=x.action,reason=x.reason,
        credit_date=x.credit_date.isoformat() if x.credit_date else None,credit_reference=x.credit_reference,
        credit_amount=str(x.credit_amount) if x.credit_amount is not None else None,
        receiving_account_id=x.receiving_account_id,receiving_account_code=x.receiving_account_code,
        existing_transaction_id=x.existing_transaction_id,created_at=x.created_at.isoformat()) for x in history]
    return result
