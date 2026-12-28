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
def body(bid,day,slots,request_id=None,quote='200.00'):
    return {'client_request_id':request_id or str(uuid.uuid4()),'booking_id':bid,'service_date':day,'actor_id':12,'expected_additional_price':quote,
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
    assert first.json()['base_total']=='0.00' and first.json()['choices'][0]['note']=='No onion'
    assert c.get(path(bid,day)).json()['included_remaining']==1
    assert c.post('/breakfast/service/reserve',json=p,headers=h).json()==first.json()
    changed={**p,'choices':[{'guest_slot':1,'charge_kind':'included','catalog_item_id':1,'note':'Changed'}]}
    assert c.post('/breakfast/service/reserve',json=changed,headers=h).status_code==409
    assert c.post('/breakfast/service/reserve',json=body(bid,day,[(1,'included','')]),headers=h).status_code==409
    assert c.post('/breakfast/service/reserve',json=body(bid,day,[(3,'included','')]),headers=h).status_code==400
    second=body(bid,day,[(2,'included','Eggs well done'),(3,'additional','No sauce')])
    r=c.post('/breakfast/service/reserve',json=second,headers=h);assert r.status_code==200,r.text
    assert [x['base_price'] for x in r.json()['choices']]==['0.00','200.00']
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
    assert c.get('/breakfast/service/allowances/'+day,headers={'X-Breakfast-Service-Key':'incorrect-synthetic-key'}).status_code==401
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
    migrate('0020_breakfast_preselection')
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='reception_payment_observations'").fetchone()[0]==0
    migrate('0021_reception_payment_evidence')
    with sqlite3.connect(path) as c:
        assert 'reported_destination_key' not in {row[1] for row in c.execute('PRAGMA table_info(reception_payment_observations)')}
    migrate('0023_cash_custody_observations')
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('pool_first_entry_evidence','pool_cash_close_evidence')").fetchone()[0]==0
    migrate('head')
    with sqlite3.connect(path) as c:
        assert {'reported_destination_key','reported_destination_label','reported_destination_account_id','reported_destination_account_code'} <= {row[1] for row in c.execute('PRAGMA table_info(reception_payment_observations)')}
        assert {'verified_receiving_account_id','verified_receiving_account_code','normalized_credit_reference'} <= {row[1] for row in c.execute('PRAGMA table_info(reception_payment_observations)')}
        assert c.execute('SELECT COUNT(*) FROM reception_payment_observations').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM reception_payment_decisions').fetchone()[0]==0
        assert before==(c.execute('SELECT * FROM bookings').fetchall(),c.execute('SELECT * FROM room_breakfast_logs').fetchall())
        assert c.execute('SELECT version_num FROM alembic_version').fetchone()[0]=='0027_pool_complete_day_evidence'
        assert c.execute('SELECT COUNT(*) FROM cash_custody_observations').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM pool_first_entry_evidence').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM pool_cash_close_evidence').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM pool_online_first_entry_evidence').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM pool_online_canonical_links').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM pool_complete_day_evidence').fetchone()[0]==0
        assert {'payment_purpose','pool_adults','pool_children','pool_service_date','pool_window_key'} <= {row[1] for row in c.execute('PRAGMA table_info(reception_payment_observations)')}
        assert all(c.execute('SELECT COUNT(*) FROM '+name).fetchone()[0]==0 for name in ('breakfast_allowances','breakfast_reservations','breakfast_guest_slots','breakfast_plan_slots'))

@pytest.mark.parametrize('legacy_date_kind',['timestamp','unknown'])
def test_legacy_timestamp_or_unknown_date_cannot_double_redeem(ctx,legacy_date_kind):
    db,actor,c,bid,day,h=ctx
    db.add(RoomBreakfastLog(breakfast_no='LEGACY-LOOSE',booking_id=bid,meal_date=(day+'T08:00:00' if legacy_date_kind=='timestamp' else None),quantity=1))
    db.commit()
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==409
    assert db.query(BreakfastAllowance).count()==0


def test_owner_price_changed_new_reservations_only_and_stale_quote_safe(ctx):
    from app.services.system_settings_service import save_system_settings
    db,actor,c,bid,day,h=ctx
    initial=c.get(path(bid,day)).json();assert initial['additional_price']=='200.00'
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==200
    original=body(bid,day,[(3,'additional','First extra')])
    first=c.post('/breakfast/service/reserve',json=original,headers=h);assert first.status_code==200,first.text
    assert first.json()['additional_price_snapshot']=='200.00' and first.json()['base_total']=='200.00'
    save_system_settings(db,{'hospitality':{'additional_breakfast_price':'235.50'}},updated_by='fixture-owner')
    assert c.get(path(bid,day)).json()['additional_price']=='235.50'
    assert c.post('/breakfast/service/reserve',json=original,headers=h).json()==first.json()
    stale=body(bid,day,[(4,'additional','New extra')])
    rejected=c.post('/breakfast/service/reserve',json=stale,headers=h)
    assert rejected.status_code==409 and rejected.json()['detail']['code']=='breakfast_quote_changed'
    assert db.query(BreakfastReservation).count()==1 and db.query(BreakfastGuestSlot).count()==1
    exact=body(bid,day,[(4,'additional','New extra')],quote='235.50')
    updated=c.post('/breakfast/service/reserve',json=exact,headers=h)
    assert updated.status_code==200,updated.text
    assert updated.json()['base_total']=='235.50' and updated.json()['choices'][0]['base_price']=='235.50'
    assert db.query(MoneyTransaction).count()==db.query(JournalEntry).count()==db.query(StockMovement).count()==0


def test_daily_reset_excludes_arrival_and_allows_checkout_morning_after_checkout(ctx,monkeypatch):
    from app.services import breakfast_entitlement as service
    db,actor,c,bid,day,h=ctx
    now=date.fromisoformat(day);prior=(now-timedelta(days=1)).isoformat();arrival=(now-timedelta(days=2)).isoformat()
    b=db.get(Booking,bid);b.check_in=arrival;db.commit()
    assert c.put(path(bid,arrival),json={'included_count':2,'confirmed':True}).status_code==400
    monkeypatch.setattr(service,'business_today',lambda:prior)
    assert c.put(path(bid,prior),json={'included_count':2,'confirmed':True}).status_code==200
    assert c.post('/breakfast/service/reserve',json=body(bid,prior,[(1,'included','Prior morning')]),headers=h).status_code==200
    monkeypatch.setattr(service,'business_today',lambda:day)
    b=db.get(Booking,bid);b.status='checked_out';db.commit()
    confirmed=c.put(path(bid,day),json={'included_count':2,'confirmed':True});assert confirmed.status_code==200,confirmed.text
    assert confirmed.json()['included_remaining']==2
    current=c.get('/breakfast/service/allowances/'+day,headers=h);assert current.status_code==200 and len(current.json())==1
    assert c.get('/breakfast/service/allowances/'+prior,headers=h).json()==[]
    assert c.post('/breakfast/service/reserve',json=body(bid,day,[(1,'included','Checkout morning')]),headers=h).status_code==200
    assert db.query(BreakfastGuestSlot).count()==2
    assert c.put(path(bid,(now+timedelta(days=1)).isoformat()),json={'included_count':2,'confirmed':True}).status_code==400

def test_night_before_plan_edit_cancel_reserve_and_no_financial_events(ctx,monkeypatch):
    from app.services import breakfast_plans
    from app.models.entities import BreakfastPlanSlot
    db,actor,c,bid,day,h=ctx
    monkeypatch.setenv('ACCOUNTING_BREAKFAST_PRESELECTION_ENABLED','true')
    monkeypatch.setattr(breakfast_plans,'catalog',lambda key: {'meals':[{'catalog_item_id':1,'name':'Pancakes'}],'drinks':breakfast_plans.DRINKS})
    tomorrow=(date.fromisoformat(day)+timedelta(days=1)).isoformat()
    db.get(Booking,bid).check_out=tomorrow;db.commit()
    endpoint=f'/breakfast/plans/{bid}/{tomorrow}'
    assert c.put(path(bid,tomorrow),json={'included_count':2,'confirmed':True}).status_code==200
    payload={'guest_slot':1,'expected_revision':0,'catalog_item_id':1,'drink_choice':'brewed_coffee','note':'No butter'}
    saved=c.put(endpoint,json=payload);assert saved.status_code==200,saved.text
    assert saved.json()['revision']==1
    assert c.put(endpoint,json=payload).json()==saved.json()
    assert c.put(endpoint,json={**payload,'drink_choice':'sikwate'}).status_code==409
    assert c.put(endpoint,json={**payload,'expected_revision':1,'drink_choice':'sikwate'}).json()['revision']==2
    assert c.get('/breakfast/service/plans/'+tomorrow,headers=h).json()[0]['drink_choice']=='sikwate'
    assert c.get('/breakfast/service/plans/'+tomorrow).status_code==401
    actor.permissions={'bookings.view'}
    assert c.put(endpoint,json=payload).status_code==403
    actor.permissions={'bookings.view','bookings.edit'}
    assert c.put(path(bid,tomorrow),json={'included_count':1,'confirmed':True}).status_code==409
    assert c.put(endpoint,json={'guest_slot':1,'expected_revision':2,'cancel':True}).json()['status']=='cancelled'
    assert c.get('/breakfast/service/plans/'+tomorrow,headers=h).json()==[]
    assert all(db.query(model).count()==0 for model in (BreakfastReservation,BreakfastGuestSlot,MoneyTransaction,JournalEntry,BookingFolioLine,StockMovement,RoomBreakfastLog))
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==200
    endpoint=f'/breakfast/plans/{bid}/{day}'
    assert c.put(endpoint,json=payload).status_code==200
    p=body(bid,day,[(1,'included','No butter')])
    assert c.post('/breakfast/service/reserve',json=p,headers=h).status_code==400
    p['choices'][0].update(drink_choice='brewed_coffee',plan_revision=2)
    assert c.post('/breakfast/service/reserve',json=p,headers=h).status_code==409
    p['choices'][0]['plan_revision']=1
    result=c.post('/breakfast/service/reserve',json=p,headers=h)
    assert result.status_code==200,result.text
    assert c.post('/breakfast/service/reserve',json=p,headers=h).json()==result.json()
    assert c.get(endpoint).json()['plans'][0]['status']=='reserved'
    assert c.put(endpoint,json={**payload,'expected_revision':1,'cancel':True}).status_code==409
    assert db.query(BreakfastPlanSlot).count()==2 and db.query(BreakfastGuestSlot).count()==1
    assert all(db.query(model).count()==0 for model in (MoneyTransaction,JournalEntry,BookingFolioLine,StockMovement,RoomBreakfastLog))

def test_breakfast_plan_revision_audit_individual_actor_and_atomicity(ctx,monkeypatch):
    import json
    from app.services import breakfast_plans
    from app.models.entities import AuditEvent, BreakfastPlanSlot
    db,actor,c,bid,day,h=ctx
    monkeypatch.setenv('ACCOUNTING_BREAKFAST_PRESELECTION_ENABLED','true')
    monkeypatch.setattr(breakfast_plans,'catalog',lambda key: {'meals':[{'catalog_item_id':1,'name':'Pancakes'}],'drinks':breakfast_plans.DRINKS})
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==200
    endpoint=f'/breakfast/plans/{bid}/{day}'
    def events():
        return db.query(AuditEvent).filter_by(entity_type='breakfast_plan_slot').order_by(AuditEvent.id).all()
    actor.id=101
    payload={'guest_slot':1,'expected_revision':0,'catalog_item_id':1,'drink_choice':'brewed_coffee','note':'Fixture only'}
    created=c.put(endpoint,json=payload)
    assert created.status_code==200,created.text
    assert c.put(endpoint,json=payload).json()==created.json()
    actor.id=102;actor.username='fictional-security'
    assert c.put(endpoint,json={**payload,'drink_choice':'sikwate'}).status_code==409
    changed={**payload,'expected_revision':1,'drink_choice':'sikwate'}
    assert c.put(endpoint,json=changed).status_code==200
    assert c.put(endpoint,json=changed).status_code==200
    actor.permissions={'bookings.view'}
    assert c.put(endpoint,json={'guest_slot':1,'expected_revision':2,'cancel':True}).status_code==403
    actor.permissions={'bookings.view','bookings.edit'}
    real_audit=breakfast_plans.record_audit
    def failed_audit(*args,**kwargs):
        raise ValueError('Synthetic audit failure')
    monkeypatch.setattr(breakfast_plans,'record_audit',failed_audit)
    assert c.put(endpoint,json={'guest_slot':1,'expected_revision':2,'cancel':True}).status_code==400
    assert db.query(BreakfastPlanSlot).one().revision==2
    assert len(events())==2
    monkeypatch.setattr(breakfast_plans,'record_audit',real_audit)
    assert c.put(endpoint,json={'guest_slot':1,'expected_revision':2,'cancel':True}).status_code==200
    rows=events()
    assert [(r.action,r.user_id,r.username) for r in rows]==[
        ('created',101,'front-desk'),('updated',102,'fictional-security'),('cancelled',102,'fictional-security')]
    assert len({r.correlation_id for r in rows})==3
    assert json.loads(rows[0].before_json)=={}
    assert json.loads(rows[1].before_json)['drink_choice']=='brewed_coffee'
    assert json.loads(rows[1].after_json)['drink_choice']=='sikwate'
    assert json.loads(rows[2].after_json)['status']=='cancelled'
    assert [json.loads(r.after_json)['revision'] for r in rows]==[1,2,3]
    assert all(json.loads(r.after_json)['booking_id']==bid for r in rows)
    assert all(db.query(model).count()==0 for model in (BreakfastReservation,BreakfastGuestSlot,MoneyTransaction,JournalEntry,BookingFolioLine,StockMovement,RoomBreakfastLog))


def test_named_staff_breakfast_planning_is_narrow_and_default_off(ctx,monkeypatch):
    from app.services import breakfast_plans
    from app.models.entities import AuditEvent, BreakfastPlanSlot
    db,actor,c,bid,day,h=ctx
    actor.id=101;actor.is_active=True;actor.must_change_password=False
    monkeypatch.setenv('ACCOUNTING_BREAKFAST_PRESELECTION_ENABLED','true')
    monkeypatch.setattr(breakfast_plans,'catalog',lambda key: {'meals':[{'catalog_item_id':1,'name':'Pancakes'}],'drinks':breakfast_plans.DRINKS})
    assert c.put(path(bid,day),json={'included_count':2,'confirmed':True}).status_code==200
    rooms='/breakfast/staff-planning/'+day
    endpoint=f'/breakfast/staff-planning/{bid}/{day}'
    payload={'guest_slot':1,'expected_revision':0,'catalog_item_id':1,'drink_choice':'brewed_coffee'}
    monkeypatch.delenv('ACCOUNTING_BREAKFAST_STAFF_PLANNING_ENABLED',raising=False)
    monkeypatch.setenv('ACCOUNTING_BREAKFAST_RECEPTION_USER_IDS','101')
    monkeypatch.setenv('ACCOUNTING_BREAKFAST_SECURITY_USER_IDS','102')
    assert c.get(rooms).status_code==403
    monkeypatch.setenv('ACCOUNTING_BREAKFAST_STAFF_PLANNING_ENABLED','true')
    actor.permissions=set()
    assert c.get(path(bid,day)).status_code==403
    assert c.put(path(bid,day),json={'included_count':1,'confirmed':True}).status_code==403
    assert c.get(rooms).status_code==409
    c.headers['X-Planning-Operator']='101'
    listed=c.get(rooms)
    assert listed.status_code==200,listed.text
    assert listed.headers['Cache-Control']=='no-store'
    assert listed.json()['rooms'][0]['room_name']=='Room 101'
    assert 'additional_price' not in listed.text and 'guest_name' not in listed.text
    assert c.get(endpoint).status_code==200
    assert c.put(endpoint,json=payload).status_code==200
    actor.id=102;actor.username='fictional-security';actor.role='employee'
    # A Front Desk tab cannot read, change or cancel as the next named Security user.
    assert c.get(rooms).status_code==409
    assert c.get(endpoint).status_code==409
    for change in ({**payload,'expected_revision':1,'drink_choice':'sikwate'},
                   {'guest_slot':1,'expected_revision':1,'cancel':True}):
        stopped=c.put(endpoint,json=change)
        assert stopped.status_code==409 and stopped.headers['Cache-Control']=='no-store'
    assert db.query(BreakfastPlanSlot).one().revision==1
    assert db.query(AuditEvent).filter_by(entity_type='breakfast_plan_slot').count()==1
    c.headers['X-Planning-Operator']='102'
    assert c.put(endpoint,json={**payload,'expected_revision':1,'drink_choice':'sikwate'}).status_code==200
    assert c.put(endpoint,json={**payload,'expected_revision':1,'drink_choice':'sikwate'}).status_code==200
    assert c.put(endpoint,json={**payload,'expected_revision':1,'drink_choice':'brewed_coffee'}).status_code==409
    assert c.put(endpoint,json={**payload,'expected_revision':2,'price':0}).status_code==422
    actor.id=103
    assert c.get(rooms).status_code==403
    assert c.put(endpoint,json={**payload,'expected_revision':2}).status_code==403
    actor.id=102;actor.must_change_password=True
    assert c.get(rooms).status_code==403
    actor.must_change_password=False;actor.is_active=False
    assert c.get(rooms).status_code==403
    actor.is_active=True;actor.role='owner'
    assert c.get(rooms).status_code==403
    actor.role='employee'
    monkeypatch.setenv('ACCOUNTING_BREAKFAST_RECEPTION_USER_IDS','101,102')
    assert c.get(rooms).status_code==403
    monkeypatch.setenv('ACCOUNTING_BREAKFAST_RECEPTION_USER_IDS','101,broken')
    assert c.get(rooms).status_code==403
    assert db.query(BreakfastPlanSlot).one().revision==2
    rows=db.query(AuditEvent).filter_by(entity_type='breakfast_plan_slot').order_by(AuditEvent.id).all()
    assert [(row.user_id,row.action) for row in rows]==[(101,'created'),(102,'updated')]
    assert all(db.query(model).count()==0 for model in (BreakfastReservation,BreakfastGuestSlot,MoneyTransaction,JournalEntry,BookingFolioLine,StockMovement,RoomBreakfastLog))
