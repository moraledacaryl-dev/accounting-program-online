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
        assert head == '0020_breakfast_preselection'
        columns = set(connection.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'users'")).scalars())
        assert {'must_change_password', 'session_version'} <= columns
        tables = set(connection.execute(text("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'public'")).scalars())
    for table in ('auth_login_failures','revoked_access_tokens','mutation_idempotency','operations_outbox_events','money_transactions','sale_orders','payable_adjustments','supplier_credits','supplier_credit_applications','supplier_credit_application_reversals','channel_payout_booking_links','channel_booking_stay_snapshots','breakfast_allowances','breakfast_reservations','breakfast_guest_slots','breakfast_plan_slots'):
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
