from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import text

from app.core.settings import settings
from app.db.database import SessionLocal, engine
from app.models.entities import FinancialAccount, MenuItem, MoneyTransaction, Payable, SaleOrder
from app.models.mutation_idempotency import MutationIdempotency
from app.models.operations_outbox import OperationsOutboxEvent
from app.schemas.cashflow import MoneyTransactionCreate, PayableCreate, PayablePayPayload
from app.schemas.common import SaleOrderCreate
from app.services.auth_security_service import clear_login_failures, login_failure_key, recent_login_failure_count, record_login_failure
from app.services.cashflow_service import create_money_transaction, ensure_default_financial_accounts
from app.services.operations_outbox_service import enqueue_operations_event
from app.services.payable_atomicity_service import create_payable_idempotent, pay_payable_idempotent
from app.services.restaurant_service import create_sale_order

pytestmark = pytest.mark.skipif(engine.dialect.name != 'postgresql', reason='PostgreSQL CI lane only')


def test_postgresql_migration_head_and_auth_security_tables_exist():
    with engine.connect() as connection:
        head = connection.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
        assert head == '0029_cash_denominations'
        columns = set(connection.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'users'")).scalars())
        assert {'must_change_password', 'session_version'} <= columns
        tables = set(connection.execute(text("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'public'")).scalars())
    with engine.connect() as connection:
        custody_fields=set(connection.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name='cash_custody_observations'")).scalars())
        assert {'opening_denominations','closing_denominations'} <= custody_fields
        fields=set(connection.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name='reception_payment_observations'")).scalars())
        assert {'verified_receiving_account_id','verified_receiving_account_code','normalized_credit_reference','verified_credit_key','reported_destination_key','reported_destination_label','reported_destination_account_id','reported_destination_account_code','payment_purpose','pool_adults','pool_children','pool_service_date','pool_window_key'} <= fields
    for table in ('auth_login_failures','revoked_access_tokens','mutation_idempotency','operations_outbox_events','money_transactions','sale_orders','payable_adjustments','supplier_credits','supplier_credit_applications','supplier_credit_application_reversals','channel_payout_booking_links','channel_booking_stay_snapshots','breakfast_allowances','breakfast_reservations','breakfast_guest_slots','breakfast_plan_slots','reception_payment_observations','reception_payment_decisions','cash_custody_observations','pool_first_entry_evidence','pool_cash_close_evidence','pool_online_first_entry_evidence','pool_online_canonical_links','pool_complete_day_evidence','historical_cash_evidence'):
        assert table in tables


def test_postgresql_money_transaction_idempotency_and_balance_update():
    external_id = f'pass62-money-{uuid4()}'
    with SessionLocal() as db:
        ensure_default_financial_accounts(db)
        account = db.query(FinancialAccount).filter(FinancialAccount.code == 'BNK-01').one()
        opening_balance = float(account.current_balance or 0)
        payload = MoneyTransactionCreate(direction='in', financial_account_id=account.id, amount=250, payment_method='gcash', external_source='pass62_postgresql_ci', external_id=external_id)
        first = create_money_transaction(db, payload); replay = create_money_transaction(db, payload); db.refresh(account)
        assert replay['id'] == first['id']
        assert db.query(MoneyTransaction).filter(MoneyTransaction.external_id == external_id).count() == 1
        assert float(account.current_balance or 0) == opening_balance + 250


def test_postgresql_pos_sale_replay_is_idempotent():
    marker = uuid4().hex[:12]; external_id = f'pass62-sale-{marker}'
    with SessionLocal() as db:
        item = MenuItem(name=f'Pass 62 PostgreSQL Item {marker}', module_slug='restaurant', category='CI', price=125, is_active=True)
        db.add(item); db.commit(); db.refresh(item)
        payload = SaleOrderCreate(order_no=f'P62-{marker}', order_date='2026-08-26', strict_inventory=False, external_source='dedicated_pos_cloud', external_id=external_id, lines=[{'menu_item_id': item.id, 'quantity': 1, 'unit_price': 125, 'discount_amount': 0}])
        first = create_sale_order(db, payload); replay = create_sale_order(db, payload)
        assert replay.id == first.id
        assert db.query(SaleOrder).filter(SaleOrder.external_id == external_id).count() == 1
        assert float(first.net_amount or 0) == 125


def test_postgresql_shared_login_failure_state_survives_sessions():
    key_hash = login_failure_key('203.0.113.62', f'pass62-{uuid4()}')
    with SessionLocal() as first_session:
        record_login_failure(first_session, key_hash); assert recent_login_failure_count(first_session, key_hash) == 1
    with SessionLocal() as second_session:
        assert recent_login_failure_count(second_session, key_hash) == 1; clear_login_failures(second_session, key_hash)
    with SessionLocal() as third_session: assert recent_login_failure_count(third_session, key_hash) == 0


def test_postgresql_payable_create_and_payment_replays_are_idempotent_and_atomic():
    marker = uuid4().hex[:12]; create_key = f'pass64-create-{marker}'; payment_key = f'pass64-payment-{marker}'
    with SessionLocal() as db:
        account = FinancialAccount(name=f'Pass 64 PostgreSQL Bank {marker}', code=f'P64-{marker}', account_type='bank', subtype='ci', currency='PHP', is_active=True, requires_daily_reconciliation=False, reconciliation_mode='none', requires_physical_count=False, variance_tolerance=0, approval_required_on_variance=False, opening_balance=1000, current_balance=1000, department='finance')
        db.add(account); db.commit(); db.refresh(account)
        create_payload = PayableCreate(supplier_name=f'Pass 64 PostgreSQL Supplier {marker}', bill_date='2026-08-27', due_date='2026-09-27', gross_amount=600)
        first, replayed = create_payable_idempotent(db, create_payload, create_key); assert replayed is False; db.commit()
        replay, replayed = create_payable_idempotent(db, create_payload, create_key); assert replayed is True; db.commit(); assert replay['id'] == first['id']
        assert db.query(Payable).filter(Payable.id == first['id']).count() == 1
        payment_payload = PayablePayPayload(amount=200, payment_date='2026-08-27', financial_account_id=account.id, payment_method='bank_transfer')
        paid, replayed = pay_payable_idempotent(db, first['id'], payment_payload, payment_key, username='pass64-ci'); assert replayed is False; db.commit()
        paid_replay, replayed = pay_payable_idempotent(db, first['id'], payment_payload, payment_key, username='pass64-ci'); assert replayed is True; db.commit()
        db.refresh(account); stored = db.get(Payable, first['id'])
        assert paid_replay['transaction']['id'] == paid['transaction']['id']
        assert float(stored.amount_paid or 0) == 200 and float(stored.balance_due or 0) == 400 and float(account.current_balance or 0) == 800
        assert db.query(MoneyTransaction).filter(MoneyTransaction.payable_id == first['id']).count() == 1
        assert db.query(MutationIdempotency).filter(MutationIdempotency.idempotency_key.in_([create_key, payment_key])).count() == 2


def test_postgresql_operations_outbox_event_id_is_idempotent(monkeypatch):
    monkeypatch.setattr(settings, 'operations_integration_enabled', True)
    marker = uuid4().hex[:12]; event_id = f'pass68-outbox-{marker}'
    with SessionLocal() as db:
        first = enqueue_operations_event(db, event_id=event_id, event_type='pass68.test', title='Pass 68 PostgreSQL outbox', summary='first enqueue', payload={'marker': marker}); assert first is not None; db.commit(); first_id = first.id
    with SessionLocal() as db:
        replay = enqueue_operations_event(db, event_id=event_id, event_type='pass68.test', title='Pass 68 PostgreSQL outbox', summary='replay', payload={'marker': marker}); assert replay is not None; db.commit(); assert replay.id == first_id
        assert db.query(OperationsOutboxEvent).filter(OperationsOutboxEvent.event_id == event_id).count() == 1
        db.query(OperationsOutboxEvent).filter(OperationsOutboxEvent.event_id == event_id).delete(); db.commit()


def test_postgresql_breakfast_guest_slot_concurrent_reservation():
    from datetime import date, timedelta
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.core.business_clock import business_today
    from app.models.entities import Booking, BreakfastAllowance, BreakfastGuestSlot, BreakfastReservation
    from app.services.breakfast_entitlement import ConfirmAllowance, Reserve, EntitlementConflict, confirm, reserve

    day = date.fromisoformat(business_today())
    with SessionLocal() as db:
        booking = Booking(guest_name='Synthetic breakfast concurrency '+uuid4().hex, room_name='CI Room', status='checked_in', check_in=(day-timedelta(days=1)).isoformat(), check_out=day.isoformat(), breakfast_included=1)
        db.add(booking); db.commit(); bid=booking.id
        confirm(db,bid,day,ConfirmAllowance(included_count=1,confirmed=True),'synthetic-ci')
    barrier = Barrier(2)
    def worker():
        with SessionLocal() as db:
            payload=Reserve(client_request_id=str(uuid4()),booking_id=bid,service_date=day,actor_id=1,choices=[{'guest_slot':1,'charge_kind':'included','catalog_item_id':1}])
            barrier.wait(timeout=10)
            try:
                return reserve(db,payload)['reservation_id']
            except EntitlementConflict:
                db.rollback(); return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _: worker(), range(2)))
    assert len([x for x in results if x])==1
    with SessionLocal() as db:
        allowance=db.query(BreakfastAllowance).filter_by(booking_id=bid).one()
        assert db.query(BreakfastGuestSlot).filter_by(allowance_id=allowance.id).count()==1
        assert db.query(BreakfastReservation).filter_by(allowance_id=allowance.id).count()==1


def test_postgresql_reception_payment_retry_and_independent_review_are_concurrent_safe(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from datetime import date
    from decimal import Decimal
    from fastapi import HTTPException
    from app.models.entities import User, ExternalEmployeeReference
    from app.models.reception_payment import ReceptionPaymentObservation, ReceptionPaymentDecision
    from app.services import reception_payment_observation as svc
    from app.services.reception_daily_scope import STAFF_SOURCE

    marker=uuid4().hex[:12]
    with SessionLocal() as db:
        drawer=FinancialAccount(code=f'RECEIPT-{marker}',name='Fictional payment drawer',account_type='cash_drawer',
            currency='PHP',is_active=True,requires_daily_reconciliation=True,requires_physical_count=True)
        staff=User(username=f'test-receipt-{marker}',role='front_desk',hashed_password='fictional',is_active=True,must_change_password=False)
        owner=User(username=f'test-owner-{marker}',role='owner',hashed_password='fictional',is_active=True,must_change_password=False)
        bank=FinancialAccount(code=f'BANK-{marker}',name='Fictional bank credit',account_type='bank',currency='PHP',is_active=True,requires_physical_count=False)
        wallet=FinancialAccount(code=f'WALLET-{marker}',name='Fictional GCash credit',account_type='ewallet',subtype='gcash',currency='PHP',is_active=True,requires_physical_count=False)
        db.add_all([drawer,staff,owner,bank,wallet]);db.flush()
        canonical=str(100000000+staff.id)
        db.add(ExternalEmployeeReference(external_source=STAFF_SOURCE,source_staff_id=canonical,
            employee_code=f'TEST-{marker}',display_name='Fictional Reception',department='Reception',primary_department='Front Desk',active=True))
        db.commit()
        staff_id,owner_id,drawer_id,drawer_code=staff.id,owner.id,drawer.id,drawer.code
        bank_id,bank_code,wallet_id,wallet_code=bank.id,bank.code,wallet.id,wallet.code
    monkeypatch.setenv('ACCOUNTING_RECEPTION_DAILY_SCOPE_ENABLED','true')
    monkeypatch.setenv('ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID',str(drawer_id))
    monkeypatch.setenv('ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE',drawer_code)
    monkeypatch.setenv('ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON','{"%s":"%s"}'%(staff_id,canonical))
    monkeypatch.setenv('ACCOUNTING_RECEPTION_DAILY_REVIEWER_IDS_JSON','["%s"]'%owner_id)
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED','true')
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_DESTINATIONS_JSON','{"%s":"%s","%s":"%s"}'%(bank_id,bank_code,wallet_id,wallet_code))
    monkeypatch.setattr(svc,'business_today',lambda:'2026-12-27')
    ref=f'BANK-{marker}'
    payload=svc.PaymentInput(request_key=uuid4(),payment_date=date(2026,12,26),method='bank_transfer',
        amount=Decimal('471.23'),online_reference=ref,issuer_receipt_no=f'RECEIPT-{marker}')
    def race(fn,other=None):
        barrier=Barrier(2)
        def worker(action):
            barrier.wait(timeout=10)
            with SessionLocal() as db:
                try:
                    return ('ok',action(db))
                except HTTPException as exc:
                    return ('error',exc.status_code)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(worker,fn),pool.submit(worker,other or fn)]
            return [f.result(timeout=25) for f in futures]
    submitted=race(lambda db:svc.submit_observation(db,staff_id,payload))
    assert all(kind=='ok' for kind,_ in submitted)
    ids={row['id'] for _,row in submitted};assert len(ids)==1
    observation_id=ids.pop()
    decision=svc.DecisionInput(expected_revision=1,action='confirm_online_credit',reason='Fictional independent credit',
        credit_date=date(2026,12,26),credit_amount=Decimal('471.23'),credit_reference=ref,receiving_account_id=bank_id)
    reviewed=race(lambda db:svc.review_observation(db,owner_id,observation_id,decision))
    assert sorted(kind for kind,_ in reviewed)==['error','ok']
    assert [value for kind,value in reviewed if kind=='error']==[409]
    with SessionLocal() as db:
        assert db.query(ReceptionPaymentObservation).filter_by(actor_id=staff_id).count()==1
        assert db.query(ReceptionPaymentDecision).filter_by(observation_id=observation_id).count()==1
        assert db.get(ReceptionPaymentObservation,observation_id).status=='received_pending_posting'
        assert db.query(MoneyTransaction).filter_by(reference_no=ref).count()==0

    # No reported online reference on either observation: independent simultaneous
    # decisions can discover a matching short reference across dates/providers.
    # Only one can confirm. The other remains held, never creates a ledger row.
    import base64
    monkeypatch.setattr(svc,'scan_quarantined_file',lambda _:None)
    def missing(method,day,suffix):
        return svc.PaymentInput(request_key=uuid4(),payment_date=day,method=method,amount=Decimal('19.99'),
            missing_reference_reason='Fictional reference unavailable',photo_mime='image/png',
            photo_base64=base64.b64encode(b'\x89PNG\r\n\x1a\n'+suffix.encode()).decode())
    with SessionLocal() as db:
        a=svc.submit_observation(db,staff_id,missing('bank_transfer',date(2026,12,25),marker+'A'))['id']
        b=svc.submit_observation(db,staff_id,missing('gcash',date(2026,12,26),marker+'B'))['id']
    short_ref='SHARED'+marker
    d1=svc.DecisionInput(expected_revision=1,action='confirm_online_credit',reason='Fictional credit A',
        credit_date=date(2026,12,25),credit_amount=Decimal('19.99'),credit_reference=short_ref,receiving_account_id=bank_id)
    d2=svc.DecisionInput(expected_revision=1,action='confirm_online_credit',reason='Fictional credit B',
        credit_date=date(2026,12,26),credit_amount=Decimal('19.99'),credit_reference='SHARED-'+marker,receiving_account_id=wallet_id)
    outcome=race(lambda db:svc.review_observation(db,owner_id,a,d1),lambda db:svc.review_observation(db,owner_id,b,d2))
    assert sorted(kind for kind,_ in outcome)==['error','ok']
    assert [value for kind,value in outcome if kind=='error']==[409]
    with SessionLocal() as db:
        records=[db.get(ReceptionPaymentObservation,x) for x in [a,b]]
        assert sum(x.status=='received_pending_posting' for x in records)==1
        assert sum(x.verified_credit_key is not None for x in records)==1
        assert db.query(MoneyTransaction).filter_by(reference_no=short_ref).count()==0

def test_postgresql_cash_custody_serializes_open_and_independent_review(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from fastapi import HTTPException
    import json
    from app.models.entities import User,ExternalEmployeeReference
    from app.models.cash_custody import CashCustodyObservation
    from app.services import cash_custody as svc
    marker=uuid4().hex[:12]
    with SessionLocal() as db:
        account=FinancialAccount(code='BOX-'+marker,name='Fictional box',account_type='cash_drawer',currency='PHP',
            is_active=True,requires_daily_reconciliation=True,requires_physical_count=True,opening_balance=100,current_balance=100)
        first=User(username='count-a-'+marker,role='staff',hashed_password='fictional',is_active=True,must_change_password=False)
        second=User(username='count-b-'+marker,role='staff',hashed_password='fictional',is_active=True,must_change_password=False)
        owner=User(username='count-owner-'+marker,role='owner',hashed_password='fictional',is_active=True,must_change_password=False)
        db.add_all([account,first,second,owner]);db.flush()
        a,b,oid,aid=first.id,second.id,owner.id,account.id
        mapping={'accounts':{'pool_money':{'id':aid,'code':account.code,'type':account.account_type}},'staff':{},'reviewers':{str(oid):owner.username}}
        for user in [first,second]:
            sid=str(200000000+user.id)
            db.add(ExternalEmployeeReference(external_source=svc.shared.STAFF_SOURCE,source_staff_id=sid,employee_code='CC-'+str(user.id),active=True,department='Reception'))
            mapping['staff'][str(user.id)]={'username':user.username,'staff_id':sid,'department':'Reception','accounts':['pool_money']}
        db.commit()
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_ENABLED','true')
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_SCOPE_JSON',json.dumps(mapping))
    def race(fn1,fn2):
        barrier=Barrier(2)
        def worker(action):
            barrier.wait(timeout=10)
            with SessionLocal() as db:
                try:return ('ok',action(db))
                except HTTPException as exc:return ('error',exc.status_code)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=[pool.submit(worker,fn1),pool.submit(worker,fn2)]
            return [f.result(timeout=25) for f in outcomes]
    def open_box(db,uid):
        p=svc.Opening(account='pool_money',request_key=uuid4(),business_date=svc.business_today(),amount='100',note='Fictional count')
        return svc.open_box(db,svc.scope(),db.get(User,uid),p)
    result=race(lambda db:open_box(db,a),lambda db:open_box(db,b))
    assert sorted(kind for kind,_ in result)==['error','ok']
    assert [v for k,v in result if k=='error']==[409]
    rid=[v['id'] for k,v in result if k=='ok'][0]
    with SessionLocal() as db:
        row=db.get(CashCustodyObservation,rid)
        assert db.query(CashCustodyObservation).filter_by(active_account_id=aid).count()==1
        svc.close_box(db,svc.scope(),db.get(User,row.actor_id),rid,svc.Actual(business_date=svc.business_today(),amount='250',note='No unresolved issue'))
    proof=svc.Review(decision='verified',opening='100',closing='250',reason='Fictional actual receipts and cash evidence')
    out=race(lambda db:svc.review(db,svc.scope(),db.get(User,oid),rid,proof),lambda db:svc.review(db,svc.scope(),db.get(User,oid),rid,proof))
    assert sorted(kind for kind,_ in out)==['error','ok']
    assert [v for k,v in out if k=='error']==[409]
    with SessionLocal() as db:
        assert db.get(CashCustodyObservation,rid).review_decision=='verified'
        assert db.get(FinancialAccount,aid).current_balance==100
        assert db.query(MoneyTransaction).filter_by(financial_account_id=aid).count()==0
