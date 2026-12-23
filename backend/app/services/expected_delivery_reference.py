"""Private, non-posting review of an owner-ordered expected delivery.

Receipt quantities and prices are Inventory evidence, not Accounting charges.
Only an already-posted original outgoing payment may be matched. A missing,
ambiguous, reversed, foreign-currency or underfunded payment stays unmatched.
"""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import UUID
from datetime import datetime
import hashlib
from sqlalchemy import text

from app.models.entities import FinancialAccount, IntegrationReviewItem, MoneyTransaction, JournalEntry
from app.services.journal_integrity_service import validate_journal

PREFIX = 'procurement.expected_delivery.'
PREPAID_RECEIVED = PREFIX + 'prepaid_received'
COD_RECEIVED = PREFIX + 'cod_received'
COD_PAYMENT = PREFIX + 'cod_payment_reported'
STAFF_PURCHASE = 'procurement.staff_purchase.owner_reviewed'
PRIVATE_TYPES = {'expected_delivery_receipt', 'expected_delivery_cod_payment','staff_supply_purchase'}
EVENTS = {PREPAID_RECEIVED, COD_RECEIVED, COD_PAYMENT}


def loads(raw):
    try:
        return json.loads(raw or '{}')
    except (ValueError,TypeError):
        return {}


def event_type(envelope):
    return str((envelope or {}).get('event_type') or '')


def is_delivery_payload(payload):
    return (str(payload.source_entity_type) in PRIVATE_TYPES or
            event_type(payload.payload).startswith(PREFIX) or event_type(payload.payload)==STAFF_PURCHASE)


def is_delivery_row(row):
    return row.source_entity_type in PRIVATE_TYPES or event_type(loads(row.payload_json)).startswith(PREFIX) or event_type(loads(row.payload_json))==STAFF_PURCHASE


def _uuid(value, label):
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise ValueError(f'{label} must be a valid UUID.') from None


def _decimal(value, label):
    try:
        amount=Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > Decimal('1000000000'):
            raise ValueError()
        return amount
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f'{label} is missing or invalid.') from None


def _money(value, label='Amount'):
    return _decimal(value,label).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)


def _text(value,label):
    result=str(value or '').strip()
    if not result or len(result)>2000:
        raise ValueError(f'{label} is required.')
    return result


def _staff_purchase(payload):
    data=payload.payload.get('data')
    if payload.source_app.strip().lower()!='operations' or payload.source_entity_type!='staff_supply_purchase' or not isinstance(data,dict):
        raise ValueError('Staff purchase approval must arrive from Operations.')
    try:
        identity=str(int(data.get('staff_purchase_id')))
        owner=int(data.get('reviewed_by_owner_id'))
        submitter=int(data.get('submitted_by_operations_user_id'))
        if int(identity)<=0 or owner<=0 or submitter<=0 or identity!=payload.source_entity_id or payload.source_revision!=1 or payload.source_event_id!=f'staff-supply-purchase:{identity}:owner-approved':
            raise ValueError()
        reviewed=datetime.fromisoformat(str(data.get('reviewed_at')).replace('Z','+00:00'))
        if reviewed.tzinfo is None:
            raise ValueError()
    except (TypeError,ValueError):
        raise ValueError('Staff purchase identity and owner review timestamp required.') from None
    expected_status='pending_staff_reimbursement_review' if data.get('paid') is True else 'pending_supplier_outstanding_review'
    if data.get('reconciliation_status')!=expected_status or type(data.get('paid')) is not bool:
        raise ValueError('Staff purchase must be owner-approved for follow-up with explicit paid status.')
    if payload.financial_effect!='reference_only' or payload.amount!=0 or payload.proposed_account_id or payload.proposed_journal:
        raise ValueError('Staff purchase proposal is reference only, not a payable, expense or reimbursement.')
    if payload.currency.upper()!='PHP' or data.get('currency','PHP')!='PHP':
        raise ValueError('Staff purchase must be PHP.')
    value=_money(data.get('actual_amount'),'Reported purchase amount')
    if value<=0:
        raise ValueError('Reported purchase amount must be positive.')
    ref=_text(data.get('receipt_reference'),'Receipt or invoice reference')
    _text(data.get('item_description'),'Item description')
    _text(data.get('owner_review_note'),'Owner review note')
    _text(data.get('reviewed_by_owner_name'),'Owner name')
    _text(data.get('submitted_by_name'),'Staff name')
    if not data.get('paid'):
        _text(data.get('supplier_name'),'Unpaid supplier name')
    links={'target_type':'staff_supply_purchase','target_id':identity,
           'purchase_id':identity,'submitted_by_id':submitter,'reviewer_id':owner,
           'payment_mode':'staff_paid' if data['paid'] else 'supplier_unpaid',
           'reported_amount':str(value),'receipt_reference':ref,
           'payment_reference':data.get('payment_reference'),
           'payment_review_status':expected_status,'supplier_name':data.get('supplier_name')}
    return payload.model_copy(update={'proposed_links':links,'idempotency_key':f'ops-staff-purchase-review:{identity}',
                                      'proposed_account_id':None,'proposed_journal':None,'financial_effect':'reference_only','amount':0})


def staff_purchase_duplicate(db,payload):
    if event_type(payload.payload)!=STAFF_PURCHASE:
        return None
    links=payload.proposed_links
    # Protect re-use of the documentary reference with a transaction-scoped
    # PostgreSQL lock, then compare normalized receipt/payment identifiers.
    refs={str(v).strip().casefold() for v in (links.get('receipt_reference'),links.get('payment_reference')) if v}
    if db.get_bind().dialect.name=='postgresql':
        for ref in sorted(refs):
            lock_id=int.from_bytes(hashlib.sha256(('staff-purchase:'+ref).encode()).digest()[:8],byteorder='big',signed=True)
            db.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':lock_id})
    for prior in db.query(IntegrationReviewItem).filter(IntegrationReviewItem.source_app=='operations',
             IntegrationReviewItem.source_entity_type=='staff_supply_purchase').all():
        if prior.source_entity_id==payload.source_entity_id:
            continue
        previous=loads(prior.proposed_links_json)
        norm=lambda value:str(value or '').strip().casefold()
        invoice=norm(links.get('receipt_reference')); old_invoice=norm(previous.get('receipt_reference'))
        payment=norm(links.get('payment_reference')); old_payment=norm(previous.get('payment_reference'))
        supplier=norm(links.get('supplier_name')); old_supplier=norm(previous.get('supplier_name'))
        duplicate_invoice=invoice and invoice==old_invoice and (not supplier or not old_supplier or supplier==old_supplier)
        duplicate_payment=bool((payment and payment in {old_payment,old_invoice}) or (old_payment and old_payment==invoice))
        if duplicate_invoice or duplicate_payment:
            return prior
    return None


def normalize_delivery(payload):
    if not is_delivery_payload(payload):
        return payload
    event=event_type(payload.payload)
    if event==STAFF_PURCHASE:
        return _staff_purchase(payload)
    data=payload.payload.get('data')
    if payload.source_app.strip().lower()!='inventory' or event not in EVENTS or not isinstance(data,dict):
        raise ValueError('Expected-delivery event must be an authenticated Inventory receipt or COD payment report.')
    typ='expected_delivery_cod_payment' if event==COD_PAYMENT else 'expected_delivery_receipt'
    uuid_field='payment_report_id' if event==COD_PAYMENT else 'receipt_id'
    identity=_uuid(data.get(uuid_field),uuid_field)
    delivery_id=_uuid(data.get('delivery_id'),'Delivery ID')
    if payload.source_entity_type!=typ or payload.source_entity_id!=identity or payload.source_revision!=1:
        raise ValueError('Expected-delivery event identity or revision does not match its immutable receipt/report.')
    if payload.financial_effect!='reference_only' or payload.amount!=0 or payload.proposed_account_id or payload.proposed_journal:
        raise ValueError('Expected-delivery evidence must be reference only: amount zero, no posting account or journal.')
    if payload.currency.upper()!='PHP' or data.get('currency')!='PHP':
        raise ValueError('Expected-delivery currency must be PHP.')
    mode='prepaid' if event==PREPAID_RECEIVED else 'cod'
    if data.get('payment_mode')!=mode:
        raise ValueError('Expected-delivery payment mode does not match event.')
    links={'target_type':typ,'target_id':identity,'delivery_id':delivery_id,'payment_mode':mode}
    if event!=COD_PAYMENT:
        _uuid(data.get('stock_document_id'),'Stock document ID')
        _text(data.get('supplier_id'),'Supplier ID')
        lines=data.get('lines')
        if not isinstance(lines,list) or not lines or len(lines)>500:
            raise ValueError('Expected-delivery receipt requires costed acceptance lines.')
        value=Decimal(0); rejected=False
        for line in lines:
            if not isinstance(line,dict):
                raise ValueError('Invalid receipt line.')
            _text(line.get('item_id'),'Item ID')
            qty=_decimal(line.get('accepted_quantity'),'Accepted quantity')
            reject=_decimal(line.get('rejected_quantity'),'Rejected quantity')
            cost=_decimal(line.get('unit_cost'),'Unit cost')
            value+=qty*cost
            rejected=rejected or reject>0
        value=value.quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
        supplied=(payload.proposed_links or {}).get('accepted_value')
        if supplied is None or _money(supplied)!=value:
            raise ValueError('Accepted value does not equal the costed receipt lines.')
        links.update(accepted_value=str(value), rejected_quantity_present=rejected)
    if event==PREPAID_RECEIVED:
        if data.get('cod_amount_due') is not None:
            raise ValueError('Prepaid receipt cannot contain a COD amount.')
        reference=_text(data.get('payment_reference'),'Original prepaid reference')
        if len(reference)>255:
            raise ValueError('Original prepaid reference is too long.')
        _text(data.get('payment_evidence'),'Original payment evidence')
        links.update(payment_reference=reference,payment_review_status='pending_original_payment_review')
    elif event==COD_RECEIVED:
        links.update(cod_amount_due=str(_money(data.get('cod_amount_due'),'COD due')),
                     payment_review_status='pending_cod_review')
    else:
        authorized=_money(data.get('authorized_amount'),'Authorized COD amount')
        actual=_money(data.get('actual_amount'),'Actual COD amount')
        if actual<=0 or actual>authorized or (actual!=authorized and not str(data.get('discrepancy') or '').strip()):
            raise ValueError('Reported COD payment must be positive, within owner-authorized amount, with any difference explained.')
        links.update(authorized_amount=str(authorized),actual_amount=str(actual),
                     payment_review_status='pending_actual_payment_review')
        if data.get('payment_reference'):
            reference=_text(data.get('payment_reference'),'Actual COD payment reference')
            if len(reference)>255:
                raise ValueError('Actual COD payment reference is too long.')
            links['payment_reference']=reference
        _text(data.get('payment_evidence'),'Actual COD payment evidence')
    key=('expected-delivery-cod-payment:' if event==COD_PAYMENT else 'expected-delivery-receipt:')+identity
    # Source controls event naming, Accounting controls unique immutable physical identity.
    return payload.model_copy(update={'proposed_links':links,'idempotency_key':key,
                                      'proposed_account_id':None,'proposed_journal':None,
                                      'financial_effect':'reference_only','amount':0})


def same_delivery(existing,payload):
    return (existing.source_app==payload.source_app.strip().lower() and existing.source_entity_type==payload.source_entity_type
            and existing.source_entity_id==payload.source_entity_id and existing.source_event_id==payload.source_event_id
            and existing.source_revision==payload.source_revision
            and loads(existing.payload_json)==payload.payload
            and loads(existing.proposed_links_json)==payload.proposed_links
            and existing.financial_effect=='reference_only' and existing.amount==0)



def _verified_journal(db,journal):
    if not journal or journal.status!='posted' or journal.is_reversed or journal.reversed_from_id:
        return False
    try:
        validate_journal(db,journal.entry_date,journal.lines,check_accounts=False)
    except ValueError:
        return False
    return True

def preview_delivery(db,row,*,lock=False):
    """Match conservative exact original reference; never write ledger records."""
    data=loads(row.payload_json).get('data') or {}
    links=loads(row.proposed_links_json)
    event=event_type(loads(row.payload_json))
    if event==STAFF_PURCHASE:
        paid=links.get('payment_mode')=='staff_paid'
        return {'status':'pending_reimbursement_review' if paid else 'pending_supplier_invoice_review',
                'message':('Staff reports already paid. Verify receipt and actual personal payment; reimbursement requires separate owner approval and one Accounting settlement.' if paid else
                           'Supplier is reportedly unpaid. Verify supplier invoice, receipt and outstanding balance before any separately approved payable.'),
                'can_link':False,'reported_amount':links.get('reported_amount'),
                'receipt_reference':links.get('receipt_reference')}
    if event==COD_RECEIVED:
        reports=db.query(IntegrationReviewItem).filter(IntegrationReviewItem.source_app=='inventory',
                    IntegrationReviewItem.source_entity_type=='expected_delivery_cod_payment',IntegrationReviewItem.status=='accepted').all()
        report=next((r for r in reports if loads(r.proposed_links_json).get('delivery_id')==links.get('delivery_id')),None)
        if not report:
            return {'status':'cod_review_required','message':'COD receipt remains separate; owner must first link a verified actual COD payment report. No payable or payment from receiving.','can_link':False}
        proof=preview_delivery(db,report,lock=lock)
        if proof.get('status')!='linked_cod_payment':
            return {'status':'cod_review_required','message':'The linked COD payment report no longer verifies. Investigate original payment.','can_link':False}
        value=_money(links.get('accepted_value'),'Accepted receipt cost')
        previous=Decimal(0)
        receipts=db.query(IntegrationReviewItem).filter(IntegrationReviewItem.source_entity_type=='expected_delivery_receipt',
                    IntegrationReviewItem.status=='accepted', IntegrationReviewItem.id!=row.id).all()
        for receipt in receipts:
            record=loads(receipt.validation_json).get('delivery_reconciliation') or {}
            if record.get('cod_payment_report_review_id')==report.id:
                previous+=_money(record.get('accepted_value'))
        remaining=_money(proof['original_amount'])-previous-value
        if value<=0 or remaining<0:
            return {'status':'amount_exception','message':'Accepted COD receipt cost exceeds actual payment allocation or is zero. Resolve separately.','can_link':False}
        return {**proof,'status':'linked_cod_receipt' if row.status=='accepted' else 'matched_cod_receipt','can_link':row.status!='accepted',
                'cod_payment_report_review_id':report.id,'accepted_value':str(value),
                'unallocated_after_receipt':str(remaining),'delivery_id':links['delivery_id'],
                'refund_review_required':remaining>0 or bool(links.get('rejected_quantity_present')),
                'message':'Verified COD payment report found. Linking receipt creates no additional payment.'}
    accepted=loads(row.validation_json).get('delivery_reconciliation')
    if row.status=='accepted' and accepted:
        original_query=db.query(MoneyTransaction).filter(MoneyTransaction.id==accepted.get('original_transaction_id'))
        original=original_query.with_for_update().first() if lock else original_query.first()
        journal=db.get(JournalEntry,original.journal_entry_id) if original and original.journal_entry_id else None
        if (not original or original.direction!='out' or original.status!='posted' or original.is_reversed or original.reversed_from_id
                or not _verified_journal(db,journal)
                or original.reference_no!=accepted.get('payment_reference')
                or _money(original.amount)!=_money(accepted.get('original_amount'))):
            return {**accepted,'status':'linked_payment_exception','can_link':False,'message':'Previously linked original payment was changed, reversed or removed. Investigate the original transaction or refund; never post a second expense from this receipt.'}
        return accepted
    ref=links.get('payment_reference')
    if event==COD_PAYMENT and not ref:
        return {'status':'cod_review_required','can_link':False,'message':'Original COD accounting reference missing. Obtain verified payment reference and proof; do not post again.'}
    value=_money(links.get('actual_amount') if event==COD_PAYMENT else links.get('accepted_value'),'Accepted value')
    base={'can_link':False,'accepted_value':str(value),'payment_reference':ref,
          'refund_review_required':bool(links.get('rejected_quantity_present'))}
    # Exact reference is intentionally conservative: no fuzzy merchant/amount search
    # and no automatic posting when Accounting hasn't recorded the original payment.
    query=db.query(MoneyTransaction).filter(MoneyTransaction.reference_no==ref)
    if lock:
        query=query.with_for_update()
    rows=query.order_by(MoneyTransaction.id).all()
    if len(rows)!=1:
        return {**base,'status':'unmatched_original_payment' if not rows else 'ambiguous_original_payment',
                'message':'No unique Accounting payment matches this exact reference. Investigate the original payment; do not create another expense.'}
    tx=rows[0]
    account=db.get(FinancialAccount,tx.financial_account_id)
    journal=db.get(JournalEntry,tx.journal_entry_id) if tx.journal_entry_id else None
    if (tx.status!='posted' or tx.is_reversed or tx.reversed_from_id or tx.direction!='out'
            or not account or account.currency.upper()!=row.currency or not _verified_journal(db,journal)):
        return {**base,'status':'invalid_original_payment','message':'Matched record is not an unreversed, posted outgoing payment with an Accounting journal in PHP.'}
    allocated=Decimal(0)
    # All attempts for this original payment serialize on its transaction row.
    # Never allocate the same payment to two unrelated delivery IDs.
    candidates=db.query(IntegrationReviewItem).filter(
        IntegrationReviewItem.source_app=='inventory',IntegrationReviewItem.source_entity_type.in_(PRIVATE_TYPES),
        IntegrationReviewItem.status=='accepted',IntegrationReviewItem.id!=row.id).all()
    for prior in candidates:
        previous=loads(prior.validation_json).get('delivery_reconciliation') or {}
        if previous.get('original_transaction_id')==tx.id:
            if event==COD_PAYMENT or event_type(loads(prior.payload_json))!=PREPAID_RECEIVED or previous.get('delivery_id')!=links['delivery_id']:
                return {**base,'status':'payment_already_allocated','message':'Original payment is linked to a different expected delivery. Investigate before linking.'}
            allocated+=_money(previous.get('accepted_value'),'Previously accepted value')
    total=_money(tx.amount,'Original payment amount')
    remaining=total-allocated-value
    trial={**base,'original_transaction_id':tx.id,'original_payment_date':tx.transaction_date,
           'original_amount':str(total),'previously_allocated':str(allocated),
           'unallocated_after_receipt':str(remaining),'delivery_id':links['delivery_id']}
    if value<=0 or remaining<0 or (event==COD_PAYMENT and remaining!=0):
        return {**trial,'status':'amount_exception','message':'Receipt exceeds available original payment value or has zero accepted value. Resolve payment/refund separately.'}
    return {**trial,'status':'matched_cod_payment' if event==COD_PAYMENT else 'matched_original_payment','can_link':True,
            'refund_review_required':base['refund_review_required'] or remaining>0,
            'message':'Original payment found. Linking this receipt creates no new payable, cash transaction, journal, or expense.'}
