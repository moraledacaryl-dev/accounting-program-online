from datetime import date,timedelta
from types import SimpleNamespace
import uuid
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app.db.database import Base,get_db
from app.models.entities import Booking,BreakfastAllowance,BreakfastReservation,BreakfastGuestSlot,RoomBreakfastLog,MoneyTransaction,JournalEntry,BookingFolioLine,StockMovement
from app.api import deps,breakfast_entitlement,reservations
from app.services.breakfast_entitlement import order_identity
from app.core.business_clock import business_today

@pytest.fixture
def ctx(monkeypatch):
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        today=date.fromisoformat(business_today())
        b=Booking(guest_name='Fixture Guest',room_name='Room 101',status='checked_in',check_in=(today-timedelta(days=1)).isoformat(),check_out=today.isoformat(),breakfast_included=2)
        db.add(b);db.commit()
        actor=SimpleNamespace(username='front-desk',role='front_desk',permissions={'bookings.view','bookings.edit','staff_meals.manage'})
        app=FastAPI();app.include_router(breakfast_entitlement.router,prefix='/breakfast');app.include_router(reservations.router,prefix='/reservations')
        app.dependency_overrides[get_db]=lambda:db;app.dependency_overrides[deps.get_current_user]=lambda:actor
        monkeypatch.setattr(deps,'get_user_permission_keys',lambda _,user:user.permissions)
        key='unit-test-breakfast-scoped-credential-not-real'
        monkeypatch.setenv('ACCOUNTING_POS_BREAKFAST_KEY',key)
        with TestClient(app) as client:yield db,actor,client,b.id,today.isoformat(),{'X-Breakfast-Service-Key':key}
    engine.dispose()

def path(bid,day):return f'/breakfast/allowances/{bid}/{day}'
def body(bid,day,slots,request_id=None):
    return {'client_request_id':request_id or str(uuid.uuid4()),'booking_id':bid,'service_date':day,'actor_id':12,
            'choices':[{'guest_slot':slot,'charge_kind':kind,'catalog_item_id':1,'note':note} for slot,kind,note in slots]}
def test_explicit_allowance_partial_and_additional_booking_slot_idempotency(ctx):
    db,actor,c,bid,day,h=ctx
    p=body(bid,day,[(1,'included','No onion')])
    assert c.post('/breakfast/service/reserve',json=p,headers=h).status_code==400
    assert c.put(path(bid,day),json={'included_count':3,'confirmed':True}).status_code==400
    confirmed=c.put(path(bid,day),json={'included_count':2,'confirmed':True})
    assert confirmed.status_code==200 and confirmed.json()['configured'] is True
    assert confirmed.json()==c.get(path(bid,day)).json()
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).json()==confirmed.json()
    first=c.post('/breakfast/service/reserve',json=p,headers=h);assert first.status_code==200,first.text
    assert first.json()['base_total']==0 and first.json()['choices'][0]['note']=='No onion'
    assert c.get(path(bid,day)).json()['included_remaining']==1
    assert c.post('/breakfast/service/reserve',json=p,headers=h).json()==first.json()
    changed={**p,'choices':[{'guest_slot':1,'charge_kind':'included','catalog_item_id':1,'note':'Changed'}]}
    assert c.post('/breakfast/service/reserve',json=changed,headers=h).status_code==409
    assert c.post('/breakfast/service/reserve',json=body(bid,day,[(1,'included','')]),headers=h).status_code==409
    assert c.post('/breakfast/service/reserve',json=body(bid,day,[(3,'included','')]),headers=h).status_code==400
    second=body(bid,day,[(2,'included','Eggs well done'),(3,'additional','No sauce')])
    r=c.post('/breakfast/service/reserve',json=second,headers=h);assert r.status_code==200,r.text
    assert [x['base_price'] for x in r.json()['choices']]==[0,200]
    assert c.get(path(bid,day)).json()['included_remaining']==0
    assert c.put(path(bid,day),json={'included_count':1,'confirmed':True}).status_code==409
    assert c.post('/breakfast/service/link/'+second['client_request_id'],json={'pos_order_uuid':str(uuid.uuid4()),'pos_order_no':'P-1'},headers=h).status_code==409
    link={'pos_order_uuid':order_identity(second['client_request_id']),'pos_order_no':'P-1'}
    a=c.post('/breakfast/service/link/'+second['client_request_id'],json=link,headers=h);assert a.status_code==200,a.text
    assert c.post('/breakfast/service/link/'+second['client_request_id'],json=link,headers=h).json()==a.json()
    assert db.query(BreakfastGuestSlot).count()==3 and db.query(BreakfastReservation).count()==2
    assert all(db.query(model).count()==0 for model in (MoneyTransaction,JournalEntry,BookingFolioLine,StockMovement,RoomBreakfastLog))
    legacy=c.post('/reservations/breakfast-logs',json={'booking_id':bid,'meal_date':day,'menu_item_id':1,'quantity':1,'charged_amount':0})
    assert legacy.status_code==400 and 'POS guest slots' in legacy.text

def test_privacy_and_legacy_conflict(ctx,monkeypatch):
    db,actor,c,bid,day,h=ctx
    actor.permissions={'bookings.view'}
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==403
    assert c.get('/breakfast/service/allowances/'+day).status_code==401
    monkeypatch.delenv('ACCOUNTING_POS_BREAKFAST_KEY')
    actor.permissions={'bookings.edit','bookings.view'}
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==503
    assert c.get(path(bid,day)).json()['configured'] is False
    assert c.get('/breakfast/service/allowances/'+day,headers=h).status_code==503
    actor.permissions={'bookings.edit'}
    monkeypatch.setenv('ACCOUNTING_POS_BREAKFAST_KEY',h['X-Breakfast-Service-Key'])
    db.add(RoomBreakfastLog(breakfast_no='LEGACY',booking_id=bid,meal_date=day,quantity=1));db.commit()
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==409
    assert db.query(BreakfastAllowance).count()==0

def test_cancelled_booking_cannot_start_pending_reservation_again(ctx):
    db,actor,c,bid,day,h=ctx
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==200
    p=body(bid,day,[(1,'included','')]);assert c.post('/breakfast/service/reserve',json=p,headers=h).status_code==200
    db.get(Booking,bid).status='cancelled';db.commit()
    assert c.post('/breakfast/service/reserve',json=p,headers=h).status_code==400
    assert c.post('/breakfast/service/reserve',json=body(bid,day,[(2,'included','')]),headers=h).status_code==400
    # If POS already made the physical order, its immutable linkage can still arrive after cancellation.
    linked=c.post('/breakfast/service/link/'+p['client_request_id'],json={'pos_order_uuid':order_identity(p['client_request_id']),'pos_order_no':'P-1'},headers=h)
    assert linked.status_code==200
    assert c.post('/breakfast/service/reserve',json=p,headers=h).json()['state']=='linked'
    assert db.query(BreakfastGuestSlot).count()==1

def test_explicit_service_date_and_price_tamper(ctx):
    db,actor,c,bid,day,h=ctx
    outside=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
    assert c.put(path(bid,outside),json={'included_count':2,'confirmed':True}).status_code==400
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==200
    p=body(bid,day,[(1,'included','')]);p['choices'][0]['base_price']=500
    assert c.post('/breakfast/service/reserve',json=p,headers=h).status_code==422
    assert db.query(BreakfastGuestSlot).count()==0

def test_populated_breakfast_migration_preserves_legacy(tmp_path):
    import os, subprocess, sys, sqlite3
    from pathlib import Path
    path=tmp_path/'breakfast-accounting.db'
    env={**os.environ,'DATABASE_URL':'sqlite:///'+str(path)}
    def migrate(rev):
        subprocess.run([sys.executable,'-m','alembic','upgrade',rev],cwd=Path(__file__).resolve().parents[1],env=env,check=True,capture_output=True)
    migrate('0018_staff_password_change')
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO bookings(id,guest_name,room_name,channel,status,check_in,check_out,gross_amount,deposit_amount,breakfast_included) VALUES (1,'Fixture','101','Walk-in','checked_in','2026-12-24','2026-12-25',3500,500,2)")
        c.execute("INSERT INTO room_breakfast_logs(id,breakfast_no,booking_id,meal_date,quantity,charged_amount,charge_to_room,cogs_amount) VALUES (1,'BF-HIST',1,'2026-12-24',2,200,1,100)")
        before=(c.execute('SELECT * FROM bookings').fetchall(),c.execute('SELECT * FROM room_breakfast_logs').fetchall())
    migrate('head')
    with sqlite3.connect(path) as c:
        assert before==(c.execute('SELECT * FROM bookings').fetchall(),c.execute('SELECT * FROM room_breakfast_logs').fetchall())
        assert c.execute('SELECT version_num FROM alembic_version').fetchone()[0]=='0019_breakfast_entitlement'
        assert all(c.execute('SELECT COUNT(*) FROM '+name).fetchone()[0]==0 for name in ('breakfast_allowances','breakfast_reservations','breakfast_guest_slots'))

@pytest.mark.parametrize('legacy_date_kind',['timestamp','unknown'])
def test_legacy_timestamp_or_unknown_date_cannot_double_redeem(ctx,legacy_date_kind):
    db,actor,c,bid,day,h=ctx
    db.add(RoomBreakfastLog(breakfast_no='LEGACY-LOOSE',booking_id=bid,meal_date=(day+'T08:00:00' if legacy_date_kind=='timestamp' else None),quantity=1))
    db.commit()
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==409
    assert db.query(BreakfastAllowance).count()==0
