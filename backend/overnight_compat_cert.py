import os,subprocess,sys,uuid
from sqlalchemy import text
from app.db.database import SessionLocal
assert os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('ENVIRONMENT')=='test'
assert os.environ.get('DATABASE_URL')=='postgresql+psycopg://accounting:accounting@127.0.0.1:5432/accounting_breakfast_compat_ci'
def migrate():
    subprocess.run([sys.executable,'-m','alembic','upgrade','head'],check=True)
from datetime import date,timedelta
from app.core.business_clock import business_today
from app.models.entities import Booking,BreakfastAllowance,BreakfastReservation,BreakfastGuestSlot,MoneyTransaction,JournalEntry,BookingFolioLine,StockMovement
from app.services.breakfast_entitlement import ConfirmAllowance,Reserve,Link,confirm,reserve,link,state,order_identity
with SessionLocal() as db:
    day=date.fromisoformat(business_today())
    booking=Booking(guest_name='Synthetic fixture',room_name='DEMO',status='checked_in',check_in=(day-timedelta(days=1)).isoformat(),check_out=day.isoformat(),breakfast_included=2)
    db.add(booking);db.commit();bid=booking.id
    confirm(db,bid,day,ConfirmAllowance(included_count=2,confirmed=True),'fixture')
    payload=Reserve(client_request_id=str(uuid.uuid4()),booking_id=bid,service_date=day,actor_id=21,expected_additional_price='200.00',choices=[{'guest_slot':1,'charge_kind':'included','catalog_item_id':1,'note':'Synthetic'}])
    original=reserve(db,payload)
    linked=link(db,payload.client_request_id,Link(pos_order_uuid=order_identity(payload.client_request_id),pos_order_no='DEMO-P-1'))
    assert linked['state']=='linked' and original['base_total']=='0.00'
    raw=db.get(BreakfastReservation,payload.client_request_id).request_json
    digest=db.get(BreakfastReservation,payload.client_request_id).request_digest
    assert db.query(BreakfastGuestSlot).count()==1
    assert all(db.query(m).count()==0 for m in (MoneyTransaction,JournalEntry,BookingFolioLine,StockMovement))
migrate()
with SessionLocal() as db:
    assert db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()=='0020_breakfast_preselection'
    assert db.execute(text("SELECT COUNT(*) FROM breakfast_plan_slots")).scalar_one()==0
    row=db.get(BreakfastReservation,payload.client_request_id)
    assert row.request_json==raw and row.request_digest==digest
    assert reserve(db,payload)==linked
    assert state(db,db.query(BreakfastAllowance).one())['included_remaining']==1
    assert db.query(BreakfastGuestSlot).count()==1
    assert all(db.query(m).count()==0 for m in (MoneyTransaction,JournalEntry,BookingFolioLine,StockMovement))
print('OLD ACCOUNTING RUNTIME + ADDITIVE MIGRATION: POPULATED RESERVATION, ORIGINAL DIGEST AND REPLAY PASS')
