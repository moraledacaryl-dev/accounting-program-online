"""Fictional protected room proof and separate read-only service."""
from datetime import datetime, timedelta, timezone
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import api_router
from app.db.database import Base, get_db
from app.models.entities import Room, SystemSetting, Booking, Beds24BookingMap
from app.services import reception_room_catalog as catalog
from app.services.parent_room_registry import read_parent_registry
from test_reception_room_catalog import product, response, config, PROPERTY

KEY = "fictional-parent-registry-key-37j9cz91x8p7m"
PATH = "/api/integrations/reception/parent-room-registry"


def test_parent_registry_old_cache_subset_complete_new_proof_and_no_guest_fields(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread":False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    cfg = config({"11":101,"12":102,"13":103,"14":104})
    evidence = catalog.project_catalog(response(
        product(11), product(12,deps=(13,14),logic="allRoomsAvailable"),
        product(13,deps=(12,14),logic="allRoomsAvailable"),
        product(14,deps=(12,13),logic="allRoomsAvailable")),
        PROPERTY,cfg,{101,102,103,104},virtual_rooms=("14",),dependency_physical_rooms=("12","13"),now=now)
    with Session(engine) as db:
        db.add_all([Room(id=101,room_no="101",name="Fictional room A",is_active=True),
                    Room(id=102,room_no="102",name="Fictional room B",is_active=True),
                    Room(id=103,room_no="103",name="Fictional room C",is_active=True),
                    Room(id=104,room_no="104",name="Fictional combined",is_active=True),
                    SystemSetting(key="integrations",value_json=json.dumps({"beds24":cfg})),
                    SystemSetting(key=catalog.CACHE_KEY,value_json=json.dumps(evidence))])
        db.commit()
        monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED","true")
        cache = db.query(SystemSetting).filter_by(key=catalog.CACHE_KEY).one()
        assert read_parent_registry(db,PROPERTY,now=now,service_key=cfg["access_token"]) is None
        complete = read_parent_registry(db,PROPERTY,now=now)
        assert complete["coverage"] == "complete_verified_room_registry"
        assert complete["physical_room_count"] == 3
        assert complete["room_names"] == ["Fictional room A","Fictional room B","Fictional room C"]
        assert set(complete) == {"coverage","property_id","business_date","observed_at","catalog_verified_at","physical_room_count","room_names"}
        old = {**evidence}
        old.pop("source_product_count")
        cache.value_json = json.dumps(old);db.commit()
        subset = read_parent_registry(db,PROPERTY,now=now)
        assert subset["coverage"] == "verified_mapped_room_subset"
        assert subset["physical_room_count"] == 3
        assert "combined" not in str(subset)
        assert read_parent_registry(db,PROPERTY,now=now+timedelta(hours=24)) is None
        assert read_parent_registry(db,"999",now=now) is None
        cache.value_json = json.dumps({**evidence,"invalidated_at":now.isoformat()});db.commit()
        assert read_parent_registry(db,PROPERTY,now=now) is None
        cache.value_json = json.dumps(evidence);db.get(Room,103).is_active=False;db.commit()
        inactive = read_parent_registry(db,PROPERTY,now=now)
        assert inactive["coverage"] == "verified_mapped_room_subset" and inactive["physical_room_count"] == 2
        monkeypatch.setenv("ACCOUNTING_PARENT_ROOM_REGISTRY_ENABLED","true")
        monkeypatch.setenv("ACCOUNTING_PARENT_ROOM_REGISTRY_PROPERTY_ID",PROPERTY)
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID",PROPERTY)
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED","true")
        monkeypatch.setenv("ACCOUNTING_PARENT_ROOM_REGISTRY_KEY",KEY)
        app=FastAPI();app.include_router(api_router,prefix="/api");app.dependency_overrides[get_db]=lambda:db
        with TestClient(app,client=("127.0.0.1",50000)) as client:
            assert client.get(PATH).status_code == 401
            assert client.get(PATH,headers={"X-Parent-Room-Registry-Key":KEY}).status_code == 200
            assert client.get(PATH,headers={"X-Parent-Room-Registry-Key":KEY,"X-Forwarded-For":"1.2.3.4"}).status_code == 404
            monkeypatch.setenv("ACCOUNTING_POOL_RECEIPTS_KEY",KEY)
            assert client.get(PATH,headers={"X-Parent-Room-Registry-Key":KEY}).status_code == 503
            monkeypatch.delenv("ACCOUNTING_POOL_RECEIPTS_KEY")
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY",KEY)
            assert client.get(PATH,headers={"X-Parent-Room-Registry-Key":KEY}).status_code == 503
        assert db.query(Room).count() == 4
    engine.dispose()


def test_booked_physical_subset_combination_dedup_stale_cancelled_and_unknown(monkeypatch):
    from zoneinfo import ZoneInfo
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo("Asia/Manila")).date()
    cfg = config({"11":101,"12":102,"13":103,"14":104})
    evidence = catalog.project_catalog(response(
        product(11), product(12,deps=(13,14),logic="allRoomsAvailable"),
        product(13,deps=(12,14),logic="allRoomsAvailable"),
        product(14,deps=(12,13),logic="allRoomsAvailable")),
        PROPERTY,cfg,{101,102,103,104},virtual_rooms=("14",),dependency_physical_rooms=("12","13"),now=now)
    monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED","true")
    monkeypatch.setenv("ACCOUNTING_PARENT_BOOKED_ROOM_SUBSET_ENABLED","true")
    with Session(engine) as db:
        db.add_all([Room(id=i,room_no=str(i),name=f"Fictional {i}",is_active=True) for i in range(101,105)])
        db.add_all([SystemSetting(key="integrations",value_json=json.dumps({"beds24":cfg})),
                    SystemSetting(key=catalog.CACHE_KEY,value_json=json.dumps(evidence))])
        db.commit()
        def add(ref,rid,local,*,status="confirmed",source="confirmed",ago=0,end=1,uid="1",prop=PROPERTY,extra=None):
            booking=Booking(guest_name="Private guest never returned",external_source="beds24",
                            external_booking_id=ref,room_id=local,status=status)
            db.add(booking);db.flush()
            db.add(Beds24BookingMap(beds24_booking_id=ref,beds24_property_id=prop,sync_status="synced",
                    local_booking_id=booking.id,last_synced_at=(now-timedelta(hours=ago)).isoformat(),
                    beds24_room_id=rid,beds24_unit_id=uid,beds24_check_in=day.isoformat(),
                    beds24_check_out=(day+timedelta(days=end)).isoformat(),
                    raw_snapshot=json.dumps({"status":source,"roomQty":1,"id":ref,"guest":"Private",**(extra or {})})))
            db.commit()
        add("93","11",101,ago=25)
        add("94","11",101,status="cancelled")
        add("95","11",101,source="blocked")
        add("96","11",101,uid="999")
        add("97","11",101,end=0)
        add("98","11",101,prop="999")
        for ref, conflict in enumerate((
            {"propertyId": "999999"}, {"roomId": 12}, {"unitId": 2},
            {"arrival": (day+timedelta(days=1)).isoformat()}, {"departure": day.isoformat()},
            {"status": "request", "statusCode": "confirmed"}, {"subStatus": "unknown"},
            {"statusCode": "inquiry"}, {"bookId": 999}, {"unitId": True},
        ), 110):
            add(str(ref),"11",101,extra=conflict)
        assert read_parent_registry(db,PROPERTY,now=now)["booked_rooms"] is None
        add("91","14",104,source="new",extra={
            "propertyId": int(PROPERTY), "roomId": 14, "unitId": 1, "subStatus": "none",
            "arrival": day.isoformat(), "departure": (day+timedelta(days=1)).isoformat(),
        })
        add("92","12",102)  # overlapping component, legacy snapshot without optional fields
        result=read_parent_registry(db,PROPERTY,now=now)
        assert result["booked_rooms"]["count"]==2
        assert result["booked_rooms"]["names"]==["Fictional 102","Fictional 103"]
        assert "Private" not in str(result) and "91" not in result["booked_rooms"]["names"]
        assert "available" not in result and "occupied" not in result
        old={**evidence};old.pop("virtual_components")
        cache=db.query(SystemSetting).filter_by(key=catalog.CACHE_KEY).one()
        cache.value_json=json.dumps(old);db.commit()
        assert read_parent_registry(db,PROPERTY,now=now)["booked_rooms"]["count"]==1
        monkeypatch.delenv("ACCOUNTING_PARENT_BOOKED_ROOM_SUBSET_ENABLED")
        assert "booked_rooms" not in read_parent_registry(db,PROPERTY,now=now)
    engine.dispose()
