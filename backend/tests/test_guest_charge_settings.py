import uuid
from decimal import Decimal
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import room_folios, system_settings
from app.api.deps import get_current_user
from app.db.database import Base, get_db
from app.models.entities import Booking, BookingFolio, BookingFolioLine, User, Permission, UserPermissionOverride
from app.services.system_settings_service import guest_charge_settings


def test_owner_guest_prices_actual_folio_api():
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session=sessionmaker(bind=engine)
    with Session() as db:
        db.add_all([User(id=1,username='synthetic-owner',role='owner',hashed_password='not-a-real-password'),User(id=2,username='synthetic-desk',role='front_desk',hashed_password='not-a-real-password')])
        booking=Booking(guest_name='Synthetic Guest', room_name='Room 1',check_in='2026-12-24',check_out='2026-12-25')
        db.add(booking);db.flush()
        folio=BookingFolio(booking_id=booking.id,folio_no='TEST-FOL',status='open')
        db.add(folio);db.flush()
        folio_id=folio.id
        old=BookingFolioLine(folio_id=folio_id,line_type='extra_bed',description='Legacy imported bed',quantity=1,unit_price=240.5,amount=240.5,external_source='beds24',external_line_key='test-old')
        db.add(old)
        legacy=BookingFolioLine(folio_id=folio_id,line_type='extra_bed',description='Legacy manual bed',quantity=1,unit_price=250,amount=250)
        db.add(legacy)
        db.commit()
        assert guest_charge_settings(db)=={'additional_breakfast_price':Decimal('200.00'),'extra_bed_unit_fee':Decimal('300.00')}
    app=FastAPI();app.include_router(system_settings.router,prefix='/settings');app.include_router(room_folios.router,prefix='/folios')
    actor=SimpleNamespace(role='owner',username='synthetic-owner',id=1)
    def get_synthetic_db():
        with Session() as db: yield db
    app.dependency_overrides[get_db]=get_synthetic_db
    app.dependency_overrides[get_current_user]=lambda:actor
    client=TestClient(app)
    payload={'hospitality':{'additional_breakfast_price':'201.25','extra_bed_unit_fee':'301.15'}}
    # owner-equivalent legacy permissions use the canonical guard
    assert client.get('/settings/').status_code==200
    assert client.put('/settings/',json=payload).status_code==200
    with Session() as db:
        assert guest_charge_settings(db)=={'additional_breakfast_price':Decimal('201.25'),'extra_bed_unit_fee':Decimal('301.15')}
    for bad in ['-1','Infinity','NaN','3.123','1000001','false']:
        assert client.put('/settings/',json={'hospitality':{'extra_bed_unit_fee':bad}}).status_code==400
    assert client.get(f'/folios/{folio_id}').json()['extra_bed_unit_fee']=='301.15'
    endpoint=f'/folios/{folio_id}/lines'
    base={'line_type':'extra_bed','description':'Extra bed','quantity':3,'unit_price':301.15,'request_id':str(uuid.uuid4())}
    assert client.post(endpoint,json={**base,'quantity':1.5}).status_code==400
    assert client.post(endpoint,json={**base,'unit_price':300}).status_code==400
    assert client.post(endpoint,json={**base,'amount':1}).status_code==400
    result=client.post(endpoint,json=base);assert result.status_code==200,result.text
    lines=result.json()['lines'];created=[x for x in lines if x['external_source']=='accounting_guest_charge'][0]
    assert (created['quantity'],created['unit_price'],created['amount'])==(3,301.15,903.45)
    assert client.put('/settings/',json={'hospitality':{'extra_bed_unit_fee':'400.25'}}).status_code==200
    retry=client.post(endpoint,json=base);assert retry.status_code==200,retry.text
    assert len(retry.json()['lines'])==3
    assert client.put(f"/folios/lines/{created['id']}",json={'amount':1}).status_code==400
    fresh=client.post(endpoint,json={'line_type':'extra_bed','description':'Another bed','quantity':1})
    assert fresh.status_code==200,fresh.text
    assert any(x['amount']==400.25 for x in fresh.json()['lines'])
    assert sorted(x['amount'] for x in fresh.json()['lines'])==[240.5,250,400.25,903.45]
    with Session() as db:
        assert db.query(BookingFolioLine).count()==4
    actor.role='front_desk';actor.username='synthetic-desk';actor.id=2
    assert client.get('/settings/').status_code==403
    assert client.get(f'/folios/{folio_id}').status_code==200
    assert client.put('/settings/',json=payload).status_code==403
    with Session() as db:
        permission=db.query(Permission).filter(Permission.key=='system_settings.manage').one()
        db.add(UserPermissionOverride(user_id=2,permission_id=permission.id,is_allowed=True));db.commit()
    assert client.put('/settings/',json={'hospitality':{'extra_bed_unit_fee':'9.00'}}).status_code==403
    assert client.put('/settings/',json={'hospitality':{'default_check_in_time':'15:00','extra_bed_unit_fee':'400.25'}}).status_code==200
    same=client.post(endpoint,json={**base,'description':'Changed detail'})
    assert same.status_code==400
    assert client.post(f"/folios/lines/{created['id']}/reverse",json={'reason':'Test correction'}).status_code==200
    with Session() as db:
        assert guest_charge_settings(db)['extra_bed_unit_fee']==Decimal('400.25')
        assert Decimal(str(db.get(BookingFolioLine,created['id']).amount))==Decimal('903.45')
        assert db.query(BookingFolioLine).count()==5

