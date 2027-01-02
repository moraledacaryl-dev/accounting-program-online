"""Fictional provider-only and protected cache contract tests."""
from datetime import date, datetime, timedelta, timezone
import json
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.db.database import Base
from app.models.entities import Room, SystemSetting
from app.services import reception_room_catalog as catalog
from app.services import parent_booked_room_proof as proof
from app.services.parent_room_registry import read_parent_registry
from test_reception_room_catalog import product, response, config, PROPERTY

DAY = date(2026, 12, 29)
def booking(i, rid=11, status="confirmed", sub="none", arrival="2026-12-29", departure="2026-12-30"):
    return {"id":i,"propertyId":int(PROPERTY),"roomId":rid,"unitId":1,"roomQty":1,
        "arrival":arrival,"departure":departure,"status":status,"subStatus":sub,
        "firstName":"Fictional", "price":999999}

def payload(rows, *, count=None, next=False):
    return {"success":True,"type":"booking","count":len(rows) if count is None else count,
        "pages":{"nextPageExists":next,**({"nextPageLink":"https://beds24.com/api/v2/bookings?page=2"} if next else {})},
        "data":rows}

def test_bounded_manila_query_and_validated_page_set(monkeypatch):
    calls=[]
    def fake(path,token,params,deadline):
        calls.append(params)
        return payload([booking(1),booking(2,status="cancelled"),booking(3,departure="2026-12-29"),booking(4,arrival="2026-12-30",departure="2026-12-31"),booking(5,status="request")])
    monkeypatch.setattr(proof,"_get",fake)
    records,pages=proof._pages("fictional",PROPERTY,DAY,1e30)
    assert pages==1 and len(records)==5
    assert dict(calls[0])["arrivalTo"]=="2026-12-30"
    assert dict(calls[0])["departureFrom"]=="2026-12-29"
    assert dict(calls[0])["propertyId"]==PROPERTY
    for key in ("includeGuests","includeInfoItems","includeInvoiceItems","includeBookingGroup"):
        assert dict(calls[0])[key]=="false"
    assert [i for i,row in records.items() if row[4]]==["1"]
    assert "Fictional" not in str(records) and "999999" not in str(records)
    monkeypatch.setattr(proof,"_get",lambda *args:payload([],count=1))
    with pytest.raises(proof.ProofUnavailable): proof._pages("fictional",PROPERTY,DAY,1e30)
    monkeypatch.setattr(proof,"_get",lambda *args:payload([]))
    assert proof._pages("fictional",PROPERTY,DAY,1e30)==({},1)

def test_distinct_physical_units_and_combined_mapping():
    reviewed={"11":{"unit_id":"1","local_room_id":101,"kind":"physical"},
              "12":{"unit_id":"1","local_room_id":102,"kind":"physical"},
              "14":{"unit_id":"1","local_room_id":104,"kind":"virtual"}}
    evidence={"virtual_components":{"14":["11","12"]}}
    cfg={"room_map_by_room_id":{"11":101,"12":102,"14":104}}
    rows=dict(proof._project_item(x,PROPERTY,DAY) for x in [booking(1),booking(2),booking(3,rid=14)])
    assert proof._physical_ids(rows,reviewed,evidence,cfg)==[101,102]
    assert proof._physical_ids({},reviewed,evidence,cfg)==[]
    bad=dict(proof._project_item(booking(4,rid=99),PROPERTY,DAY) for _ in [1])
    with pytest.raises(proof.ProofUnavailable): proof._physical_ids(bad,reviewed,evidence,cfg)
    for item in [booking(5,sub="waitlist"),{**booking(6),"roomQty":2},{**booking(7),"propertyId":999}]:
        with pytest.raises(proof.ProofUnavailable): proof._project_item(item,PROPERTY,DAY)

@pytest.mark.parametrize("status_code", [
    "cancelled", " CANCELED ", "noShow", "cancelledByGuest", "blackout", "waitlist", "nonPayment",
])
def test_provider_proof_holds_explicit_negative_secondary_status(monkeypatch, status_code):
    now = datetime(2026, 12, 29, 9, tzinfo=timezone.utc)
    monkeypatch.setattr(proof, "_now", lambda: now)
    reviewed = {"11": {"unit_id": "1", "local_room_id": 101, "kind": "physical"}}
    evidence = {"map_fingerprint": "a" * 64, "catalog_fingerprint": "b" * 64}
    cfg = {"room_map_by_room_id": {"11": 101}}
    def get(items):
        monkeypatch.setattr(proof, "_get", lambda *args: payload(items))
        return proof.pull("fictional", PROPERTY, reviewed, evidence, cfg, now=now)
    assert get([booking(1)])["physical_ids"] == [101]
    # A complete page can prove zero for a consistently cancelled booking.
    assert get([{**booking(1, status="cancelled"), "statusCode": status_code}])["physical_ids"] == []
    # Do not let contradictory optional status evidence become a count or
    # a guessed zero even when another confirmed room is still in the page.
    with pytest.raises(proof.ProofUnavailable, match="Contradictory booking status"):
        get([booking(1), {**booking(2), "statusCode": status_code}])
    # A positive or unrecognized optional code is not used to create bookings.
    assert get([{**booking(1, status="request"), "statusCode": "confirmed"}])["physical_ids"] == []
    assert get([{**booking(1), "statusCode": 1}])["physical_ids"] == [101]


def test_paged_drift_and_duplicate_fail_closed(monkeypatch):
    monkeypatch.setattr(proof,"_get",lambda path,token,params,deadline:payload([booking(1)],count=2,next=dict(params)["page"]==1))
    with pytest.raises(proof.ProofUnavailable):proof._pages("fictional",PROPERTY,DAY,1e30)
    first=[{"1":("same",)},{"1":("changed",)}]
    monkeypatch.setattr(proof,"_pages",lambda *args:(first.pop(0),2))
    with pytest.raises(proof.ProofUnavailable):proof.pull("fictional",PROPERTY,{}, {},{},now=datetime.now(timezone.utc))

def test_cached_zero_stale_failure_rollover_and_no_viewer_fetch(monkeypatch):
    engine=create_engine("sqlite://");Base.metadata.create_all(engine)
    now=datetime(2026,12,29,9,tzinfo=timezone.utc)
    cfg=config({"11":101,"12":102})
    evidence=catalog.project_catalog(response(product(11),product(12)),PROPERTY,cfg,{101,102},now=now)
    with Session(engine) as db:
        db.add_all([Room(id=101,room_no="101",name="Fictional A",is_active=True),
            Room(id=102,room_no="102",name="Fictional B",is_active=True),
            SystemSetting(key="integrations",value_json=json.dumps({"beds24":cfg})),
            SystemSetting(key=catalog.CACHE_KEY,value_json=json.dumps(evidence)),
            SystemSetting(key=proof.CACHE_KEY,value_json=json.dumps({"last_attempt_state":"verified","proof":{
                "property_id":PROPERTY,"business_date":now.astimezone(proof.ZONE).date().isoformat(),
                "observed_at":now.isoformat(),"finished_at":now.isoformat(),
                "map_fingerprint":evidence["map_fingerprint"],"catalog_fingerprint":evidence["catalog_fingerprint"],"physical_ids":[]}}))])
        db.commit()
        monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED","true")
        monkeypatch.setenv("ACCOUNTING_PARENT_BOOKED_ROOM_PROOF_ENABLED","true")
        monkeypatch.setenv("ACCOUNTING_PARENT_BOOKED_ROOM_SUBSET_ENABLED","true")
        monkeypatch.setattr(proof,"_get",lambda *args:pytest.fail("Viewer request must never call provider"))
        got=read_parent_registry(db,PROPERTY,now=now)["booked_rooms"]
        assert got["state"]=="verified" and got["count"]==0 and got["names"]==[]
        assert read_parent_registry(db,PROPERTY,now=now+timedelta(minutes=10))["booked_rooms"]["state"]=="stale"
        row=db.query(SystemSetting).filter_by(key=proof.CACHE_KEY).one()
        cached=json.loads(row.value_json);cached["last_attempt_state"]="failed";row.value_json=json.dumps(cached);db.commit()
        assert read_parent_registry(db,PROPERTY,now=now+timedelta(minutes=1))["booked_rooms"]["state"]=="stale"
        assert read_parent_registry(db,PROPERTY,now=now+timedelta(hours=8))["booked_rooms"] is None
    engine.dispose()
