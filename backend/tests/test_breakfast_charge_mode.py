from types import SimpleNamespace
import pytest
from app.schemas.common import RoomBreakfastCreate
from app.services.hospitality_service import calculate_breakfast_charge

def payload(mode, amount=None, charge_to_room=False):
    return RoomBreakfastCreate(menu_item_id=1, charge_mode=mode, charged_amount=amount, charge_to_room=charge_to_room)

def test_breakfast_count_never_becomes_money():
    booking=SimpleNamespace(breakfast_included=2)
    assert calculate_breakfast_charge(payload('included',0),booking,149,2)==0
    assert calculate_breakfast_charge(payload('paid',298),booking,149,2)==298
    assert calculate_breakfast_charge(payload('paid'),None,149.235,2)==298.47
    assert calculate_breakfast_charge(payload('manual',123),booking,149,2)==123
    assert calculate_breakfast_charge(payload(None,None,True),booking,149,2)==298
    for value in [payload('included',2),payload('included',0,True),payload('paid',2),payload('manual')]:
        with pytest.raises(ValueError):
            calculate_breakfast_charge(value,booking,149,2)
    with pytest.raises(ValueError):
        calculate_breakfast_charge(payload('included',0),None,149,1)
    for price, qty in [(149,float('nan')), (149,float('inf')), (-1,1)]:
        with pytest.raises(ValueError):
            calculate_breakfast_charge(payload('paid'),booking,price,qty)

def test_wrong_explicit_price_rejected_before_stock_or_ledger(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.db.database import Base
    from app.models.entities import Booking, MenuItem, MenuSKU, RoomBreakfastLog, Record
    from app.services import hospitality_service as service
    engine=create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        booking=Booking(guest_name='Fictional guest', breakfast_included=2)
        item=MenuItem(name='Fictional Breakfast', price=149)
        db.add_all([booking,item]); db.flush()
        variant=MenuSKU(menu_item_id=item.id,variant_name='Large',price=199)
        db.add(variant); db.commit()
        original=RoomBreakfastLog(breakfast_no='HISTORICAL-1',booking_id=booking.id,menu_item_id=item.id,quantity=1,charged_amount=80)
        db.add(original); db.commit()
        def forbidden(*args,**kwargs):
            pytest.fail('Rejected price attempted inventory or accounting mutation')
        monkeypatch.setattr(service,'expand_menu_or_sku_to_inventory_requirements',forbidden)
        monkeypatch.setattr(service,'consume_inventory_requirements',forbidden)
        monkeypatch.setattr(service,'create_approved_record',forbidden)
        for mode, amount, room in [('paid',2,False),('paid',298,False),('included',2,False),('included',0,True),('manual',-1,False)]:
            request=RoomBreakfastCreate(booking_id=booking.id,menu_item_id=item.id,sku_id=variant.id,quantity=2,charge_mode=mode,charged_amount=amount,charge_to_room=room)
            with pytest.raises(ValueError): service.create_room_breakfast_log(db,request)
            db.rollback()
        assert db.query(RoomBreakfastLog).count()==1
        assert db.query(RoomBreakfastLog).one().charged_amount==80
        assert db.query(Record).count()==0

def test_breakfast_write_permission_remains_separate(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.db.database import Base, get_db
    from app.api.deps import get_current_user
    from app.api import reservations
    from app.models.entities import User
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    current_role=['front_desk']
    roles=['front_desk','cashier','pos_integration','auditor','owner','manager','restaurant_admin']
    ids={}
    with Session(engine) as db:
        for role in roles:
            user=User(username='demo-'+role,role=role,hashed_password='synthetic')
            db.add(user); db.flush(); ids[role]=user.id
        db.commit()
    app=FastAPI()
    app.include_router(reservations.router)
    def db_for_test():
        with Session(engine) as db: yield db
    def user_for_test():
        return User(id=ids[current_role[0]],username='demo-'+current_role[0],role=current_role[0],hashed_password='synthetic')
    app.dependency_overrides[get_db]=db_for_test
    app.dependency_overrides[get_current_user]=user_for_test
    monkeypatch.setattr(reservations,'create_room_breakfast_log',lambda *a,**kw: {'synthetic':True})
    with TestClient(app) as client:
        for role in ['front_desk','cashier','pos_integration','auditor']:
            current_role[0]=role
            assert client.post('/breakfast-logs',json={'menu_item_id':1}).status_code==403
        for role in ['owner','manager','restaurant_admin']:
            current_role[0]=role
            assert client.post('/breakfast-logs',json={'menu_item_id':1}).status_code==200
