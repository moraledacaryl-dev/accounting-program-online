"""Fictional property catalog; never contacts Beds24."""
from datetime import datetime, timedelta, timezone
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models.entities import Room, RoomType, SystemSetting
from app.services import reception_room_catalog as catalog
from app.api.reception_booking_source import _room_labels
from types import SimpleNamespace

PROPERTY = "123"
TOKEN = "fictional-catalog-token-only-test-not-real"
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def product(rid, *, qty=1, uid=1, deps=(), prop=123, logic="sumAllBookings"):
    return {"id": rid, "propertyId": prop, "name": "Fictional product", "qty": qty,
            "units": [{"id": uid, "name": "", "notes": "never persist this source text"}] if uid is not None else [],
            "unitAllocation": "perBooking",
            "dependencies": {"includeSubDependencies": False,
                             "combinationLogic": {"type": logic}, "assignBookingsTo": {"type": "thisRoom"},
                             **{f"dependentRoomId{n}": deps[n-1] if n <= len(deps) else None for n in range(1,13)},
                             **{f"includeBookingsRoomId{n}": None for n in range(1,13)}}}


def response(*rooms):
    return {"success": True, "type": "property", "count": 1,
            "pages": {"nextPageExists": False}, "data": [{"id":123, "roomTypes": list(rooms)}]}


def config(maps=None, units=None):
    return {"enabled":True, "api_base_url":catalog.API, "access_token":TOKEN,
            "room_map_by_room_id":maps or {"11":101,"12":102,"13":103,"14":104},
            "room_map_by_unit_id":units or {}, "property_map_by_id":{}}


def proof(payload, cfg=None, **kwargs):
    return catalog.project_catalog(payload, PROPERTY, cfg or config(), {101,102,103,104}, now=NOW, **kwargs)


def test_reused_unit_id_is_scoped_to_each_exact_room_and_legacy_maps_untouched():
    cfg=config()
    result=proof(response(product(11),product(12),product(13,qty=2),product(14,uid=None)),cfg)
    assert result["rooms"] == {"11":{"unit_id":"1","local_room_id":101,"kind":"physical"},
                               "12":{"unit_id":"1","local_room_id":102,"kind":"physical"}}
    assert result["property_id"] == PROPERTY
    assert TOKEN not in json.dumps(result) and "never persist" not in json.dumps(result)
    for rid,local in (("11",101),("12",102)):
        m=SimpleNamespace(beds24_room_id=rid,beds24_unit_id="1",beds24_room_name="Fictional category",
                          beds24_unit_name=None,beds24_property_id=PROPERTY)
        room=SimpleNamespace(id=local,is_active=True,name=f"Fictional room {local}",room_no=str(local),
                             room_type=SimpleNamespace(name="Fictional type",is_active=True))
        b=SimpleNamespace(room=room,room_id=local)
        shared={"1":{(PROPERTY,"11"),(PROPERTY,"12")}}
        props={rid:{PROPERTY}}
        assert _room_labels(m,b,cfg,{},shared,props,result["rooms"],1)==("Fictional type",room.name)
        assert _room_labels(m,b,cfg,{},shared,props,result["rooms"],2)[1] is None
        assert _room_labels(m,b,cfg,{},shared,props,result["rooms"],None)[1] is None
        assert _room_labels(m,b,cfg,{},shared,{rid:{PROPERTY,"456"}},result["rooms"],1)[1] is None
        m.beds24_unit_id="2"
        assert _room_labels(m,b,cfg,{},shared,props,result["rooms"],1)[1] is None
        m.beds24_unit_id="1"
        b.room_id=999
        assert _room_labels(m,b,cfg,{},shared,props,result["rooms"],1)[1] is None


def test_virtual_and_reciprocal_components_only_with_explicit_reviewed_classification():
    payload=response(product(11),product(12,deps=(13,14),logic="allRoomsAvailable"),
                     product(13,deps=(12,14),logic="allRoomsAvailable"),
                     product(14,deps=(12,13),logic="allRoomsAvailable"))
    assert set(proof(payload)["rooms"])=={"11"}
    result=proof(payload,virtual_rooms=("14",),dependency_physical_rooms=("12","13"))
    assert {rid:entry["kind"] for rid,entry in result["rooms"].items()}=={
        "11":"physical","12":"physical","13":"physical","14":"virtual"}
    m=SimpleNamespace(beds24_room_id="14",beds24_unit_id="1",beds24_room_name="Fictional combination",
                      beds24_unit_name="Unit from provider",beds24_property_id=PROPERTY)
    r=SimpleNamespace(id=104,is_active=True,name="Fictional combined product",room_no="104",room_type=None)
    b=SimpleNamespace(room=r,room_id=104)
    assert _room_labels(m,b,config(),{},{"1":{(PROPERTY,"14")}}, {"14":{PROPERTY}},result["rooms"],1)==(r.name,None)
    with pytest.raises(catalog.CatalogUnavailable):
        proof(payload,virtual_rooms=("14",),dependency_physical_rooms=("12",))
    with pytest.raises(catalog.CatalogUnavailable):
        proof(payload,virtual_rooms=("99",),dependency_physical_rooms=("12","13"))


def test_property_pagination_duplicate_composite_and_conflicting_maps_fail_closed():
    for change in ({"count":2},{"pages":{"nextPageExists":True}},{"pages":{"nextPageExists":False,"nextPageLink":"unexpected"}},
                   {"pages":{}},{"type":"booking"}):
        with pytest.raises(catalog.CatalogUnavailable):
            proof(response(product(11))|change)
    with pytest.raises(catalog.CatalogUnavailable):
        proof(response(product(11,prop=456)))
    with pytest.raises(catalog.CatalogUnavailable):
        proof(response(product(11),product(11)))
    with pytest.raises(catalog.CatalogUnavailable):
        proof(response(product(11),product(12)),config({"11":101,"12":101}))
    with pytest.raises(catalog.CatalogUnavailable):
        proof(response(product(11)),config(units={"1":102}))


def test_missing_or_unsupported_room_data_never_certifies():
    complex_room=product(13)
    complex_room["dependencies"]["includeBookingsRoomId1"]=11
    payload=response(product(11),product(12,qty=3),complex_room,product(14,uid=None))
    assert set(proof(payload)["rooms"])=={"11"}


def test_cache_stale_future_changed_map_property_and_default_off(monkeypatch):
    cfg=config()
    result=proof(response(product(11),product(12)),cfg)
    dbengine=create_engine("sqlite://")
    Base.metadata.create_all(dbengine)
    with Session(dbengine) as db:
        db.add(SystemSetting(key=catalog.CACHE_KEY,value_json=json.dumps(result)))
        db.commit()
        monkeypatch.delenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED",raising=False)
        assert catalog.cached_room_catalog(db,PROPERTY,cfg,NOW)=={}
        monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED","true")
        assert set(catalog.cached_room_catalog(db,PROPERTY,cfg,NOW))=={"11","12"}
        assert catalog.cached_room_catalog(db,PROPERTY,cfg,NOW+timedelta(hours=24))=={}
        assert catalog.cached_room_catalog(db,PROPERTY,cfg,NOW-timedelta(seconds=1))=={}
        assert catalog.cached_room_catalog(db,"456",cfg,NOW)=={}
        assert catalog.cached_room_catalog(db,PROPERTY,config({"11":102,"12":101}),NOW)=={}
    dbengine.dispose()


def test_capture_only_exact_authorized_get_and_no_write_without_explicit_matching_counts(monkeypatch):
    dbengine=create_engine("sqlite://")
    Base.metadata.create_all(dbengine)
    monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED","false")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED","true")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID",PROPERTY)
    with Session(dbengine) as db:
        db.add(Room(id=101,room_no="101",name="Fictional Room",is_active=True))
        cfg=config({"11":101})
        db.add(SystemSetting(key="integrations",value_json=json.dumps({"beds24":cfg})))
        db.commit()
        calls=[]
        def fake(path,token,params,deadline):
            calls.append((path,params))
            assert token==TOKEN
            return response(product(11))
        monkeypatch.setattr(catalog,"_get",fake)
        with pytest.raises(catalog.CatalogUnavailable):
            catalog.capture(db,expected_property="456")
        assert not calls
        assert catalog.capture(db,expected_property=PROPERTY)["cached"] is False
        assert db.query(SystemSetting).filter_by(key=catalog.CACHE_KEY).count()==0
        with pytest.raises(catalog.CatalogUnavailable):
            catalog.capture(db,expected_property=PROPERTY,apply=True,expected_physical=2,expected_virtual=0)
        assert db.query(SystemSetting).filter_by(key=catalog.CACHE_KEY).count()==0
        result=catalog.capture(db,expected_property=PROPERTY,apply=True,expected_physical=1,expected_virtual=0)
        assert result["cached"] is True and result["physical"]==1
        row=db.query(SystemSetting).filter_by(key=catalog.CACHE_KEY).one()
        assert TOKEN not in row.value_json
        assert db.get(Room,101).name=="Fictional Room"
        assert all(path=="/properties" and params==[("id",PROPERTY),("includeAllRooms","true")] for path,params in calls)
        assert db.query(SystemSetting).filter_by(key="integrations").count()==1
    dbengine.dispose()


def test_catalog_transport_rejects_unscoped_or_paginated_property_before_network(monkeypatch):
    from app.services import reception_beds24_schedule as transport
    def unexpected(*args):
        pytest.fail("Unscoped catalog must not open a network connection")
    monkeypatch.setattr(transport,"build_opener",unexpected)
    for params in ([], [("includeAllRooms","true")],
                   [("id","123,456"),("includeAllRooms","true")],
                   [("id","123"),("includeAllRooms","false")],
                   [("id","123"),("includeAllRooms","true"),("page","2")]):
        with pytest.raises(transport.ScheduleUnavailable):
            transport._get("/properties",TOKEN,params,transport.time.monotonic()+10)


def test_each_virtual_component_must_reciprocate_that_exact_virtual():
    # Product 11 reciprocates 14 but not 13. Checking any virtual relationship
    # is insufficient: 13 has an orphan edge despite complete classifications.
    payload = response(
        product(11, deps=(14,), logic="allRoomsAvailable"),
        product(12, deps=(13,14), logic="allRoomsAvailable"),
        product(13, deps=(11,12), logic="allRoomsAvailable"),
        product(14, deps=(11,12), logic="allRoomsAvailable"),
    )
    with pytest.raises(catalog.CatalogUnavailable):
        proof(payload, virtual_rooms=("13","14"), dependency_physical_rooms=("11","12"))


def test_expired_virtual_classification_can_only_suppress_legacy_unit_claim(monkeypatch):
    cfg = config(units={"99":104})
    payload = response(product(11),
                       product(12, uid=42, deps=(13,14), logic="allRoomsAvailable"),
                       product(13, uid=43, deps=(12,14), logic="allRoomsAvailable"),
                       product(14, uid=99, deps=(12,13), logic="allRoomsAvailable"))
    result = proof(payload, cfg, virtual_rooms=("14",), dependency_physical_rooms=("12","13"))
    dbengine = create_engine("sqlite://")
    Base.metadata.create_all(dbengine)
    with Session(dbengine) as db:
        db.add(SystemSetting(key=catalog.CACHE_KEY, value_json=json.dumps(result)))
        db.commit()
        mapping = SimpleNamespace(beds24_room_id="14", beds24_unit_id="99",
                                  beds24_room_name="Fictional combined product", beds24_unit_name=None,
                                  beds24_property_id=PROPERTY)
        room = SimpleNamespace(id=104, is_active=True, name="Fictional local label",
                               room_no="104", room_type=None)
        booking = SimpleNamespace(room=room, room_id=104)
        args = (mapping, booking, cfg, {"14":{"99"}}, {"99":{(PROPERTY,"14")}}, {"14":{PROPERTY}})
        # The old global unit map could otherwise label this product physical.
        assert _room_labels(*args)[1] == room.name
        monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED", "true")
        expired, held = catalog.cached_room_catalog(db, PROPERTY, cfg, NOW+timedelta(hours=24),
                                                     include_virtual_holds=True)
        assert expired == {} and held == {"14"}
        assert _room_labels(*args, expired, 1, held)[1] is None
        # Drift invalidates positive proof but cannot assert physical for the prior virtual.
        drift = config({"11":102,"12":101,"13":103,"14":104}, units={"99":104})
        changed, held = catalog.cached_room_catalog(db, PROPERTY, drift, NOW, include_virtual_holds=True)
        assert changed == {} and held == {"14"}
        assert catalog.cached_room_catalog(db, "456", cfg, NOW, include_virtual_holds=True) == ({}, set())
        monkeypatch.delenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED")
        assert catalog.cached_room_catalog(db, PROPERTY, cfg, NOW, include_virtual_holds=True) == ({}, set())
    dbengine.dispose()
