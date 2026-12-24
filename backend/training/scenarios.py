"""Disposable real Accounting schemas and read-only evidence checks.

Only fixture preparation writes initial state. Completion re-reads the same
source models changed by the actual Accounting handlers; clicks never grant a pass.
"""
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import uuid
from types import SimpleNamespace

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from app.core.business_clock import business_today
from app.db.database import Base
import app.models
from app.models.entities import (
    AccountTransfer, Asset, AssetDepreciationLog, AssetDisposalLog, AssetMaintenanceLog,
    BIRBookEntry, Booking, BookingFolio, BookingFolioLine, BreakfastAllowance, BreakfastReservation, BreakfastGuestSlot, CashReconciliation,
    ChartAccount, FinancialAccount, IntegrationReviewItem, JournalEntry, JournalLine,
    MoneyTransaction, Payable, PeriodLock, Receivable, Record, RecordSettlement, User,
)
from app.schemas.cashflow import AccountTransferCreate, MoneyTransactionCreate
from app.schemas.common import AssetDisposalCreate, JournalEntryCreate
from app.services.cashflow_service import create_money_transaction, create_transfer, ensure_default_financial_accounts
from app.services.permission_service import ensure_permissions_seed
from training.curriculum import VERSION, BREAKFAST_PREVIEW_ID

IDS = dict(actor=1, cash=101, bank=102, tx=201, transfer=201, ar=301, ap=401,
           folio=501, line=601, asset=701, journal=801, review=901)
PRIVATE_REFERENCE_TASKS={'prepaid-reference','prepaid-unmatched','staff-reimbursement-reference','staff-payable-reference','cashier-private-review'}
FIXTURE_ACTOR = SimpleNamespace(username='practice_fixture',role='owner')

def engine_for(path: Path):
    path = Path(path)
    if path.is_symlink() or path.parent.is_symlink() or path.parent.name != 'accounting-training':
        raise ValueError('Practice must use a file inside its dedicated training directory.')
    if not re.fullmatch(r'attempt-[a-f0-9-]{36}\.sqlite',path.name):
        raise ValueError('Invalid practice file identity.')
    marker=path.parent/'training-only.json'
    if not marker.is_file() or json.loads(marker.read_text()).get('application')!='hidden-oasis-accounting-training':
        raise ValueError('Practice requires a marked Accounting Training directory.')
    return create_engine('sqlite:///'+str(path.resolve()), connect_args={'check_same_thread':False}, future=True)

def values(lesson, mode='guided'):
    amount={'guided':250,'assisted':375,'independent':480}[mode]
    today=business_today()
    return {**IDS, 'review':1 if lesson.id in PRIVATE_REFERENCE_TASKS else IDS['review'], 'amount':amount, 'prepaid_total':amount+50, 'due':800, 'excess':1200+amount,
        'cash_opening':5000, 'bank_opening':10000, 'excess_cash':7000+amount,
        'counted':5000-{'guided':20,'assisted':35,'independent':50}[mode],
        'counterparty':{'guided':'Practice Acacia Company','assisted':'Practice Narra Group','independent':'Practice Mahogany Events'}[mode],
        'reference':'TRN-'+lesson.id.upper()+'-'+mode.upper(), 'date':today,
        'period':today[:7], 'booking':551, 'prior_included':3, 'breakfast_count':{'guided':2,'assisted':3,'independent':1}[mode],
        'previous_morning':(date.fromisoformat(today)-timedelta(days=1)).isoformat(), 'arrival':(date.fromisoformat(today)-timedelta(days=2)).isoformat(), 'remaining':10, 'excess_depreciation':30,
        'asset_name':'Practice equipment · '+mode, 'asset_cost':12000+amount, 'salvage':1200,
        'outstanding':800-amount}

def _format(value, data):
    return value.format(**data) if isinstance(value,str) else value

def practical_question(lesson, mode):
    data=values(lesson,mode)
    choices={
        'read-account-position':('How many pesos does Practice Cash hold?',5000),
        'find-before-retry':('What amount is saved on the original practice receipt?',data['amount']),
        'read-close-control':('What actual counted amount is retained in the closed practice reconciliation?',5000),
        'read-settled-folio':('What is the settled practice folio balance?',0),
        'read-trial-balance':('What is the trial balance debit total in this practice?',data['amount']),
        'read-profit':('What is the posted practice revenue total?',data['amount']),
        'owner-overview':('How many pesos of posted revenue does Business at a glance show?',data['amount']),
        'read-aging':('What is the outstanding amount on the approved practice credit Record?',data['outstanding']),
        'read-asset-history':('How much depreciation has already been recorded on the practice asset?',80),
        'read-inbox':('Has the practice proposal been accepted? yes or no','no'),
        'prepaid-unmatched':('Can the unmatched original payment be linked? yes or no','no'),
        'cashier-private-review':('How many private owner payment or payroll reviews are visible to cashier?',0),
        'read-bir':('How many source Record entries are in the generated practice book?',1),
    }
    prompt,answer=choices.get(lesson.id,('', ''))
    return prompt,str(answer),'Open the actual practice record and read the value; do not infer it from an unrelated balance.'

def inspection_endpoint(lesson, db=None):
    return {
        'read-account-position':'/api/cashflow/summary', 'find-before-retry':'/api/cashflow/ledger',
        'read-close-control':'/api/cashflow/ledger', 'read-settled-folio':'/api/room-folios/501',
        'read-trial-balance':'/api/reports/financial-statements', 'read-profit':'/api/reports/financial-statements',
        'owner-overview':'/api/reports/financial-statements', 'read-aging':'/api/reports/ar-ap-aging', 'read-asset-history':'/api/asset-registry/depreciation-logs',
        'read-inbox':'/api/integration-review/page', 'prepaid-unmatched':'/api/integration-review/page', 'cashier-private-review':'/api/integration-review/page', 'read-bir':'/api/bir/books',
    }.get(lesson.id)

def public_lesson(lesson, mode='guided', *, include_steps=None):
    data=values(lesson,mode)
    result=asdict(lesson)
    result.pop('answer',None)
    for key in ('route','situation','concept','example','rule','question','correction'):
        result[key]=_format(result[key],data)
    show_steps=mode=='guided' if include_steps is None else include_steps
    result['steps']=[{key:_format(value,data) for key,value in asdict(step).items()} for step in lesson.steps] if show_steps else []
    result.update(reference=data['reference'], practical_question=practical_question(lesson,mode)[0],
        inspection_route=result['route'], inspection_api_path=inspection_endpoint(lesson),
        curriculum_version=VERSION, practice_file_name=None)
    return result

def _fingerprint(db, *, include_reviews=True):
    result={}
    for model in (FinancialAccount, MoneyTransaction, AccountTransfer, Receivable, Payable, Booking,
        BookingFolio, BookingFolioLine, CashReconciliation, Asset, AssetDepreciationLog,
        AssetDisposalLog, AssetMaintenanceLog, Record, RecordSettlement, JournalEntry, JournalLine,
        IntegrationReviewItem, BIRBookEntry, PeriodLock):
        if model is IntegrationReviewItem and not include_reviews:continue
        result[model.__tablename__]=[
            {column.name:str(getattr(row,column.name)) for column in model.__table__.columns}
            for row in db.query(model).order_by(model.id).all()]
    return hashlib.sha256(json.dumps(result,sort_keys=True).encode()).hexdigest()

def _baseline(db):
    return json.loads(db.execute(text('SELECT payload FROM training_baseline')).scalar_one())

def read_only_unchanged(db, actor=None):
    return _fingerprint(db)==_baseline(db)['fingerprint']

def _journal(db, data, *, draft=False):
    row=JournalEntry(id=IDS['journal'],entry_date=data['date'],reference_no=data['reference'],
        description='Fictional approved practice entry',source_module='finance',
        status='draft' if draft else 'posted',posted_by=None if draft else FIXTURE_ACTOR.username)
    db.add(row);db.flush()
    db.add_all([JournalLine(journal_entry_id=row.id,account_code='1000',account_name='Cash on Hand',debit=data['amount'],credit=0),
                JournalLine(journal_entry_id=row.id,account_code='4000',account_name='Practice Revenue',debit=0,credit=data['amount'])])
    db.commit()
    return row


def _private_reference_fixture(db,lesson,data):
    from app.schemas.integration_review import IntegrationReviewCreate
    from app.services.integration_review_service import create_review_item
    id=lesson.id
    def uid(name):return str(uuid.uuid5(uuid.NAMESPACE_URL,'isolated-accounting:'+data['reference']+':'+name))
    ref=data['reference']+'-ORIGINAL'
    paid=id in {'prepaid-reference','staff-reimbursement-reference'}
    if paid:
        amt=data['prepaid_total'] if id=='prepaid-reference' else data['amount']
        journal=JournalEntry(id=IDS['journal'],entry_date=data['date'],reference_no=ref,description='Fictional original payment',status='posted')
        db.add(journal);db.flush()
        db.add_all([JournalLine(journal_entry_id=journal.id,account_code='5000',account_name='Practice expense',debit=amt,credit=0),
                    JournalLine(journal_entry_id=journal.id,account_code='1020',account_name='Practice Bank',debit=0,credit=amt)])
        staff=id=='staff-reimbursement-reference'
        db.add(MoneyTransaction(id=IDS['tx'],transaction_date=data['date'],financial_account_id=IDS['bank'],direction='out',amount=amt,
                reference_no=ref,status='posted',journal_entry_id=journal.id,counterparty_name='Practice staff' if staff else 'Practice supplier',
                category='Staff reimbursement' if staff else 'Inventory purchase',linked_record_type='staff_supply_purchase' if staff else None,
                linked_record_id=1 if staff else None))
        db.get(FinancialAccount,IDS['bank']).current_balance=10000-amt
    if id=='staff-payable-reference':
        db.add(Payable(id=IDS['ap'],source_type='staff_supply_purchase',source_id=1,supplier_name='Practice supplier',
                       payable_type='supplier_bill',gross_amount=data['amount'],amount_paid=0,balance_due=data['amount'],
                       status='open',bill_date=data['date'],posted_at=data['date']))
    db.commit()
    if id.startswith('staff-'):
        staff_paid=id=='staff-reimbursement-reference'
        status='pending_staff_reimbursement_review' if staff_paid else 'pending_supplier_outstanding_review'
        type='staff_supply_purchase';entity='1'
        event='procurement.staff_purchase.owner_reviewed';source='operations';source_event='staff-supply-purchase:1:owner-approved'
        info={'staff_purchase_id':'1','submitted_by_operations_user_id':4,'submitted_by_name':'Practice staff',
              'reviewed_by_owner_id':1,'reviewed_by_owner_name':'Practice Owner','reviewed_at':data['date']+'T08:00:00+08:00',
              'paid':staff_paid,'actual_amount':str(data['amount']),'supplier_name':'Practice supplier','receipt_reference':data['reference']+'-INVOICE',
              'item_description':'Fictional supply purchase','payment_reference':'PERSONAL-EXAMPLE' if staff_paid else None,
              'owner_review_note':'Follow-up only','currency':'PHP','reconciliation_status':status}
        links={'target_type':type,'target_id':entity}
    else:
        type='expected_delivery_receipt';entity=uid('receipt');source='inventory';source_event=uid('event')
        event='procurement.expected_delivery.prepaid_received'
        info={'delivery_id':uid('delivery'),'receipt_id':entity,'stock_document_id':uid('stock'),
              'supplier_id':uid('supplier'),'payment_mode':'prepaid','payment_reference':ref,'payment_evidence':'Fictional supplier evidence',
              'cod_amount_due':None,'currency':'PHP','reconciliation_status':'pending_original_payment_review',
              'lines':[{'item_id':uid('item'),'accepted_quantity':'1','rejected_quantity':'0','unit_cost':str(data['amount'])}]}
        links={'target_type':type,'target_id':entity,'accepted_value':str(data['amount'])}
    item=create_review_item(db,IntegrationReviewCreate(source_app=source,source_event_id=source_event,source_entity_type=type,source_entity_id=entity,
             financial_effect='reference_only',amount=0,currency='PHP',proposed_links=links,payload={'event_type':event,'data':info}))
    assert item['id']==data['review']


def prepare(path, lesson, role, mode):
    if Path(path).exists():raise ValueError('A fresh practice file is required; existing learner evidence is never overwritten.')
    engine=engine_for(path)
    Base.metadata.create_all(engine)
    data=values(lesson,mode)
    with Session(engine) as db:
        db.add(User(id=IDS['actor'],username='training_actor',full_name='Practice employee',hashed_password='!training-no-password-login',role=role,is_active=True))
        db.add_all([FinancialAccount(id=IDS['cash'],name='Practice Cash',code='TRAIN-CASH',account_type='cash_drawer',
                    opening_balance=5000,current_balance=5000,requires_physical_count=True,requires_daily_reconciliation=True,reconciliation_mode='daily'),
                    FinancialAccount(id=IDS['bank'],name='Practice Bank',code='TRAIN-BANK',account_type='bank',
                    opening_balance=10000,current_balance=10000,requires_physical_count=False,requires_daily_reconciliation=False,reconciliation_mode='manual')])
        for code,name,kind in [('1000','Cash on Hand','asset'),('1020','Bank','asset'),('1100','Accounts Receivable','asset'),
            ('2000','Accounts Payable','liability'),('4000','Practice Revenue','income'),('5000','Operating Expense','expense'),
            ('1500','Property and Equipment','asset'),('1590','Accumulated Depreciation','asset'),('5110','Depreciation Expense','expense')]:
            db.add(ChartAccount(code=code,name=name,account_type=kind,is_active=True))
        db.commit();ensure_default_financial_accounts(db);ensure_permissions_seed(db)
        id=lesson.id
        if id in {'reverse-receipt','find-before-retry'}:
            tx=create_money_transaction(db,MoneyTransactionCreate(direction='in',financial_account_id=IDS['cash'],amount=data['amount'],
                transaction_date=data['date'],reference_no=data['reference'],category='Practice receipt',counterparty_name=data['counterparty']),username=FIXTURE_ACTOR.username)
            # The source assigns the next database ID; all exposed values use the
            # stable seeded identity rather than assuming an autoincrement value.
            row=db.get(MoneyTransaction,tx['id']); row.id=IDS['tx'];db.commit()
        if id=='reverse-transfer':
            result=create_transfer(db,AccountTransferCreate(from_account_id=IDS['cash'],to_account_id=IDS['bank'],amount=data['amount'],reference_no=data['reference']),username=FIXTURE_ACTOR.username)
            row=db.get(AccountTransfer,result['id']);row.id=IDS['transfer'];db.commit()
        if id in {'collect-receivable','refuse-overcollection'}:
            db.add(Receivable(id=IDS['ar'],counterparty_name=data['counterparty'],gross_amount=data['due'],amount_collected=0,
                balance_due=data['due'],status='open',transaction_date=data['date'],due_date=data['date'],receivable_type='guest_balance'))
        if id in {'pay-payable','refuse-overpayment'}:
            db.add(Payable(id=IDS['ap'],supplier_name=data['counterparty'],gross_amount=data['due'],amount_paid=0,
                balance_due=data['due'],status='open',bill_date=data['date'],due_date=data['date'],payable_type='supplier_bill'))
        if id=='read-close-control':
            db.add(CashReconciliation(financial_account_id=IDS['cash'],reconciliation_date=data['date'],shift_name='day',
                opening_balance=5000,expected_closing=5000,actual_counted=5000,variance=0,status='closed',locked_at=data['date'],closed_at=data['date']))
        if id==BREAKFAST_PREVIEW_ID:
            booking=Booking(id=data['booking'],guest_name='Fictional Preview Guest',room_name='Practice Room 04',status='checked_out' if mode=='independent' else 'checked_in',check_in=data['arrival'],check_out=data['date'],breakfast_included=3,gross_amount=1000,deposit_amount=1000)
            db.add(booking);db.flush()
            prior=BreakfastAllowance(booking_id=booking.id,service_date=data['previous_morning'],included_count=data['prior_included'],confirmed_by='practice_fixture')
            db.add(prior);db.flush()
            reservation=BreakfastReservation(id=str(uuid.uuid4()),allowance_id=prior.id,request_digest='0'*64,request_json='{}',actor_id=1)
            db.add(reservation);db.flush()
            db.add(BreakfastGuestSlot(allowance_id=prior.id,reservation_id=reservation.id,guest_slot=1,charge_kind='included'))
        elif lesson.module=='H':
            booking=Booking(guest_name='Practice guest · '+mode,status='confirmed',check_in=data['date'],
                check_out=(date.fromisoformat(data['date'])+timedelta(days=1)).isoformat(),gross_amount=1000,deposit_amount=1000)
            db.add(booking);db.flush()
            folio=BookingFolio(id=IDS['folio'],booking_id=booking.id,folio_no=data['reference'],status='settled' if id=='read-settled-folio' else 'open')
            db.add(folio);db.flush()
            if id!='folio-charge':
                db.add_all([BookingFolioLine(id=IDS['line'],folio_id=folio.id,line_type='room_charge',description='Practice room charge',amount=1000),
                            BookingFolioLine(folio_id=folio.id,line_type='payment',description='Practice payment evidence',amount=1000)])
        if lesson.module=='K' and id!='create-asset':
            db.add(Asset(id=IDS['asset'],name=data['asset_name'],acquisition_cost=100,useful_life_months=3,salvage_value=10))
            db.flush()
            if id in {'depreciation-cap','refuse-excess-depreciation','read-asset-history'}:
                db.add(AssetDepreciationLog(asset_id=IDS['asset'],period_key='2025-01',depreciation_date='2025-01-31',amount=80))
        db.commit()
        if id=='refuse-repeat-disposal':
            from app.api.asset_registry import dispose_asset
            dispose_asset(IDS['asset'],AssetDisposalCreate(disposal_date=data['date'],proceeds_amount=data['amount'],auto_post_accounting=True),db=db,user=FIXTURE_ACTOR)
        if id in {'post-reviewed-journal','reverse-journal','locked-period','read-trial-balance','read-profit','owner-overview'}:
            journal=_journal(db,data,draft=id in {'post-reviewed-journal','locked-period'})
            # JournalLine FKs must retain the real source-generated ID.
            data['journal']=journal.id
        if id=='locked-period':
            db.add(PeriodLock(period_key=data['period'],scope='bir',is_locked=True))
        if id=='read-aging':
            row=Record(module_slug='rooms',module_name='Rooms',category='Training',bucket='Training',item='Practice invoice',
                name=data['reference'],counterparty=data['counterparty'],amount=data['due'],direction='income',payment_method='on_account',
                workflow_status='approved',transaction_date=data['date'],due_date=data['date'])
            db.add(row);db.flush();db.add(RecordSettlement(record_id=row.id,settlement_date=data['date'],amount=data['amount']))
        if id=='read-inbox':
            db.add(IntegrationReviewItem(id=IDS['review'],source_app='pos',source_event_id=data['reference'],source_revision=1,
                source_entity_type='cash_receipt',financial_effect='cash_in',amount=data['amount'],currency='PHP',
                proposed_account_id=IDS['cash'],payload_json=json.dumps({'title':'Practice receipt proposal','reference_no':data['reference']}),
                status='ready_for_review',idempotency_key=data['reference']))
        if id in PRIVATE_REFERENCE_TASKS:
            _private_reference_fixture(db,lesson,data)
        if id=='cashier-private-review':
            db.add(IntegrationReviewItem(id=902, source_app='staff', source_event_id=data['reference']+'-PRIVATE-PAYROLL',
                source_revision=1, source_entity_type='Payroll Run', source_entity_id='DEMO-PAYROLL', financial_effect='cash_out',
                amount=100, currency='PHP', proposed_account_id=IDS['cash'],
                payload_json=json.dumps({'title':'Private fictional payroll proof','reference_no':'PRIVATE-PAYROLL-EXAMPLE'}),
                status='ready_for_review', idempotency_key=data['reference']+'-PRIVATE-PAYROLL'))

        if id=='read-bir':
            row=Record(module_slug='rooms',module_name='Rooms',category='Training',bucket='Training',item='Practice book record',
                name=data['reference'],document_ref=data['reference'],amount=data['amount'],direction='income',payment_method='cash',
                workflow_status='approved',bir_status='posted_to_bir',transaction_date=data['date'])
            db.add(row);db.commit()
            from app.services.bir_service import generate_books
            generate_books(db,data['period'])
        db.commit()
        engine_payload={**data,'fingerprint':_fingerprint(db),'financial_fingerprint':_fingerprint(db,include_reviews=False)}
        db.execute(text('CREATE TABLE training_baseline (payload TEXT NOT NULL)'))
        db.execute(text('INSERT INTO training_baseline(payload) VALUES (:payload)'),{'payload':json.dumps(engine_payload)})
        db.commit()
    engine.dispose()
    if os.name=='posix':Path(path).chmod(0o600)

def resolve_practice_route(db, lesson, mode):
    return _format(lesson.route,_baseline(db))

def recover_checkpoint(db, lesson, mode, checkpoint, actions):
    # Uncommitted forms reopen from their first action; saved form drafts are
    # restored in the browser. Actual successful source actions skip only their
    # already-saved segment. The database verifier remains authoritative.
    actual=public_lesson(lesson,mode,include_steps=True)['steps']
    for index,step in reversed(list(enumerate(actual))):
        if step['outcome'] and any(row['path'].rstrip('/')==('/api'+step['outcome']).rstrip('/')
            and (row['status']==step['outcome_status'] if step['outcome_status'] else 200<=row['status']<300) for row in actions):
            return index+1
    return 0

def verify(db, lesson, mode, actions=()):
    data=_baseline(db)
    id=lesson.id
    def amount(value):return Decimal(str(value or 0)).quantize(Decimal('.0001'))
    def eq(value,expected):return amount(value)==amount(expected)
    cash=db.get(FinancialAccount,IDS['cash']);bank=db.get(FinancialAccount,IDS['bank'])
    result=False
    refusal=next((step for step in lesson.steps if step.outcome_status),None)
    if refusal:
        endpoint='/api'+_format(refusal.outcome,data)
        reasons={
            'refuse-overdraw':'Insufficient account balance',
            'cashier-authority':'cashflow.money_out',
            'refuse-overcollection':'Collection amount cannot exceed receivable balance',
            'refuse-overpayment':'Payment amount cannot exceed payable balance',
            'refuse-excess-depreciation':'exceeds the remaining depreciable value',
            'refuse-repeat-disposal':'Asset has already been disposed',
            'locked-period':'is locked',
        }
        event=any(row['path'].rstrip('/')==endpoint.rstrip('/') and row['method']==(refusal.outcome_method or 'POST')
            and row['status']==refusal.outcome_status and reasons[id] in row.get('detail','') for row in actions)
        result=event and read_only_unchanged(db)
    elif id in {'prepaid-reference','staff-reimbursement-reference','staff-payable-reference'}:
        row=db.get(IntegrationReviewItem,data['review'])
        proof=json.loads(row.validation_json or '{}').get('delivery_reconciliation') or {} if row else {}
        expected={'prepaid-reference':'linked_original_payment','staff-reimbursement-reference':'linked_staff_reimbursement','staff-payable-reference':'linked_staff_supplier_payable'}[id]
        reference_matches=(proof.get('original_payable_id')==IDS['ap'] if id=='staff-payable-reference' else proof.get('original_transaction_id')==IDS['tx'])
        result=bool(row and row.status=='accepted' and row.reviewed_by=='training_actor' and row.financial_effect=='reference_only' and eq(row.amount,0)
                    and row.accepted_transaction_id is None and row.accepted_payable_id is None and proof.get('status')==expected and reference_matches
                    and _fingerprint(db,include_reviews=False)==data['financial_fingerprint'])
    elif id in {'receipt','receipt-with-journal','payment'}:
        rows=db.query(MoneyTransaction).filter_by(reference_no=data['reference']).all()
        direction='out' if id=='payment' else 'in'
        expected=5000+(-1 if direction=='out' else 1)*data['amount']
        result=len(rows)==1 and eq(rows[0].amount,data['amount']) and rows[0].direction==direction and rows[0].financial_account_id==IDS['cash'] and rows[0].created_by=='training_actor' and rows[0].status=='posted' and eq(cash.current_balance,expected) and ' '.join((rows[0].counterparty_name or '').split()).casefold()==' '.join(data['counterparty'].split()).casefold()
        if id=='receipt-with-journal' and result:
            journal=db.get(JournalEntry,rows[0].journal_entry_id) if rows[0].journal_entry_id else None
            result=bool(journal and journal.status=='posted' and len(journal.lines)>=2 and eq(sum(line.debit for line in journal.lines),data['amount']) and eq(sum(line.credit for line in journal.lines),data['amount']))
    elif id=='reverse-receipt':
        original=db.get(MoneyTransaction,IDS['tx'])
        reversals=db.query(MoneyTransaction).filter_by(reversed_from_id=IDS['tx']).all()
        result=original.is_reversed and len(reversals)==1 and eq(cash.current_balance,5000) and eq(reversals[0].amount,data['amount'])
    elif id=='transfer':
        rows=db.query(AccountTransfer).filter_by(reference_no=data['reference']).all()
        result=len(rows)==1 and rows[0].from_account_id==IDS['cash'] and rows[0].to_account_id==IDS['bank'] and eq(rows[0].amount,data['amount']) and eq(cash.current_balance,5000-data['amount']) and eq(bank.current_balance,10000+data['amount'])
    elif id=='reverse-transfer':
        original=db.get(AccountTransfer,IDS['transfer'])
        result=original.is_reversed and eq(cash.current_balance,5000) and eq(bank.current_balance,10000)
    elif id=='create-receivable':
        rows=db.query(Receivable).filter_by(counterparty_name=data['counterparty']).all()
        result=len(rows)==1 and eq(rows[0].gross_amount,data['due']) and eq(rows[0].balance_due,data['due']) and eq(rows[0].amount_collected,0) and eq(cash.current_balance,5000)
    elif id=='collect-receivable':
        row=db.get(Receivable,IDS['ar'])
        payments=db.query(MoneyTransaction).filter_by(receivable_id=row.id,reference_no=data['reference']).all()
        result=len(payments)==1 and eq(row.amount_collected,data['amount']) and eq(row.balance_due,data['outstanding']) and eq(cash.current_balance,5000+data['amount'])
    elif id=='create-payable':
        rows=db.query(Payable).filter_by(supplier_name=data['counterparty']).all()
        result=len(rows)==1 and eq(rows[0].gross_amount,data['due']) and eq(rows[0].balance_due,data['due']) and eq(rows[0].amount_paid,0) and eq(cash.current_balance,5000)
    elif id=='pay-payable':
        row=db.get(Payable,IDS['ap'])
        payments=db.query(MoneyTransaction).filter_by(payable_id=row.id,reference_no=data['reference']).all()
        result=len(payments)==1 and eq(row.amount_paid,data['amount']) and eq(row.balance_due,data['outstanding']) and eq(cash.current_balance,5000-data['amount'])
    elif id=='count-cash':
        rows=db.query(CashReconciliation).filter_by(financial_account_id=IDS['cash'],reconciliation_date=data['date']).all()
        result=len(rows)==1 and eq(rows[0].actual_counted,data['counted']) and eq(rows[0].expected_closing,5000) and eq(rows[0].variance,data['counted']-5000) and rows[0].notes=='Practice recount shows a documented shortage.' and eq(cash.current_balance,5000)
    elif id==BREAKFAST_PREVIEW_ID:
        rows=db.query(BreakfastAllowance).filter_by(booking_id=data['booking']).all()
        prior=next((r for r in rows if r.service_date==data['previous_morning']),None)
        current=next((r for r in rows if r.service_date==data['date']),None)
        result=bool(len(rows)==2 and prior and prior.included_count==data['prior_included'] and prior.confirmed_by=='practice_fixture'
            and current and current.included_count==data['breakfast_count'] and current.confirmed_by=='training_actor'
            and db.query(BreakfastGuestSlot).count()==1 and db.query(BreakfastGuestSlot).filter_by(allowance_id=prior.id,guest_slot=1,charge_kind='included').count()==1
            and db.query(BreakfastReservation).count()==1 and db.query(BreakfastReservation).filter_by(allowance_id=prior.id).count()==1
            and _fingerprint(db)==data['fingerprint'] and eq(cash.current_balance,5000) and eq(bank.current_balance,10000))
    elif id=='folio-charge':
        rows=db.query(BookingFolioLine).filter_by(folio_id=IDS['folio'],reference_no=data['reference']).all()
        result=len(rows)==1 and rows[0].line_type=='minibar' and eq(rows[0].amount,data['amount']) and rows[0].created_by=='training_actor' and eq(cash.current_balance,5000)
    elif id=='settle-folio':
        from app.services.guest_service import folio_balance_summary
        folio=db.get(BookingFolio,IDS['folio'])
        result=folio.status=='settled' and eq(folio_balance_summary(folio)['balance'],0) and db.query(BookingFolioLine).count()==2
    elif id=='post-reviewed-journal':
        row=db.get(JournalEntry,data['journal']);result=row.status=='posted' and row.posted_by=='training_actor' and db.query(JournalEntry).count()==1
    elif id=='reverse-journal':
        row=db.get(JournalEntry,data['journal']);reversals=db.query(JournalEntry).filter_by(reversed_from_id=row.id).all()
        result=row.is_reversed and len(reversals)==1 and reversals[0].status=='posted' and reversals[0].posted_by=='training_actor'
    elif id=='create-asset':
        rows=db.query(Asset).filter_by(name=data['asset_name']).all()
        result=len(rows)==1 and eq(rows[0].acquisition_cost,data['asset_cost']) and eq(rows[0].salvage_value,data['salvage']) and rows[0].useful_life_months==12 and db.query(JournalEntry).count()==0
    elif id=='depreciation-cap':
        rows=db.query(AssetDepreciationLog).filter_by(asset_id=IDS['asset'],period_key=data['period']).all()
        total=sum(amount(row.amount) for row in db.query(AssetDepreciationLog).filter_by(asset_id=IDS['asset']))
        result=len(rows)==1 and eq(rows[0].amount,10) and rows[0].record_id is not None and eq(total,90) and db.query(JournalEntry).count()==1
    elif id=='dispose-asset':
        rows=db.query(AssetDisposalLog).filter_by(asset_id=IDS['asset']).all()
        result=len(rows)==1 and eq(rows[0].proceeds_amount,data['amount']) and rows[0].income_record_id is not None and db.get(Asset,IDS['asset']).operational_status=='Disposed' and db.query(JournalEntry).count()==1
    evidence={'source_verified':bool(result),'reference':data['reference'],'curriculum_version':VERSION,
              'critical_pass':bool(result),'practical_score':100 if result else 0}
    if not result:evidence['correction']='The saved source evidence does not yet match the practice document. Check the payer/payee, account, amount, reference and status. Use Reset this practice if an incorrect posting was saved; your earlier attempt stays in history.'
    return bool(result),evidence

def practice_csv(*args):return None
