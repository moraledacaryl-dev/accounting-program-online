from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import reception_booking_source
from app.db.database import Base, get_db
from app.models.entities import Beds24BookingMap, Booking

KEY = "fictional-key-for-reception-booking-evidence-tests-8f421"


@pytest.fixture
def context(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        app = FastAPI()
        app.include_router(reception_booking_source.router)
        app.dependency_overrides[get_db] = lambda: db
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_ENABLED", "true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", KEY)
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", "123")
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            yield db, client
    engine.dispose()


def request(client, key=KEY):
    return client.get("/booking-source-evidence", headers={"X-Reception-Booking-Key": key})


def add_map(db, external_id, property_id, status, timestamp, *, linked=True):
    booking = Booking(guest_name="Private guest test", external_source="beds24", external_booking_id=external_id)
    db.add(booking)
    db.flush()
    db.add(Beds24BookingMap(
        beds24_booking_id=external_id, beds24_property_id=property_id, sync_status=status,
        local_booking_id=booking.id if linked else None, last_synced_at=timestamp,
        raw_snapshot='{"guest_name":"Private guest test"}', last_error="Private error detail",
    ))
    db.commit()


def test_default_off_auth_independent_keys_and_property(context, monkeypatch):
    _, client = context
    assert client.get("/booking-source-evidence").status_code == 401
    assert request(client, "another-key").status_code == 401
    monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_KEY", KEY)
    assert request(client).status_code == 503
    monkeypatch.delenv("ACCOUNTING_RECEPTION_CASH_KEY")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", "123,456")
    assert request(client).status_code == 503
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", "123")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_ENABLED", "false")
    assert request(client).status_code == 503


def test_empty_source_is_never_complete_or_zero_manifest(context):
    _, client = context
    response = request(client)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    data = response.json()
    assert set(data) == {"coverage", "complete_manifest_verified", "source_heartbeat_at",
                         "latest_linked_successful_mirror_at", "latest_mapped_error_attempt_at", "retrieved_at"}
    assert data["coverage"] == "partial_mirror_evidence"
    assert data["complete_manifest_verified"] is False
    assert data["source_heartbeat_at"] is None
    assert data["latest_linked_successful_mirror_at"] is None
    assert data["latest_mapped_error_attempt_at"] is None


def test_only_exact_property_linked_success_never_guest_data(context):
    db, client = context
    now = datetime.now(timezone.utc).replace(microsecond=0)
    stamps = [(now - timedelta(days=day)).replace(tzinfo=None).isoformat() for day in range(7, 0, -1)]
    add_map(db, "fixture-success", "123", "synced", stamps[0])
    add_map(db, "fixture-other", "456", "synced", stamps[1])
    add_map(db, "fixture-unlinked", "123", "synced", stamps[2], linked=False)
    add_map(db, "fixture-error", "123", "error", stamps[3])
    add_map(db, "fixture-error-other", "456", "error", stamps[4])
    add_map(db, "fixture-unscoped", None, "error", stamps[5])
    response = request(client)
    assert response.status_code == 200
    data = response.json()
    assert data["latest_linked_successful_mirror_at"] == stamps[0] + "+00:00"
    assert data["latest_mapped_error_attempt_at"] == stamps[3] + "+00:00"
    assert data["source_heartbeat_at"] is None and data["complete_manifest_verified"] is False
    assert "Private" not in response.text and "fixture-" not in response.text
    assert db.query(Beds24BookingMap).count() == 6


def test_future_and_unparseable_reports_are_held(context):
    db, client = context
    future = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0).isoformat()
    add_map(db, "fixture-future", "123", "synced", future)
    add_map(db, "fixture-invalid", "123", "error", "not-a-date")
    result = request(client).json()
    assert result["latest_linked_successful_mirror_at"] is None
    assert result["latest_mapped_error_attempt_at"] is None
    assert result["source_heartbeat_at"] is None


def test_historical_space_timestamp_orders_correctly_against_iso_t(context):
    db, client = context
    day = (datetime.now(timezone.utc) - timedelta(days=2)).date().isoformat()
    add_map(db, "older-iso", "123", "synced", day + "T08:00:00")
    add_map(db, "later-legacy", "123", "synced", day + " 15:30:00")
    add_map(db, "legacy-error", "123", "error", day + " 16:15:00")
    data = request(client).json()
    assert data["latest_linked_successful_mirror_at"] == day + "T15:30:00+00:00"
    assert data["latest_mapped_error_attempt_at"] == day + "T16:15:00+00:00"
    assert data["complete_manifest_verified"] is False
    assert data["source_heartbeat_at"] is None


def test_forwarded_source_is_not_private(context):
    _, client = context
    for header in ("X-Forwarded-For", "Forwarded", "X-Real-IP"):
        assert client.get("/booking-source-evidence", headers={
            "X-Reception-Booking-Key": KEY, header: "127.0.0.1"
        }).status_code == 404

def test_mirror_list_scoped_default_off_and_minimal_rows(context, monkeypatch):
    import json
    from zoneinfo import ZoneInfo
    db, client = context
    path = "/booking-mirror-list"
    headers = {"X-Reception-Booking-Key": KEY}
    assert client.get(path, headers=headers).status_code == 503
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED", "true")
    assert client.get(path).status_code == 401
    now = datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo("Asia/Manila")).date()
    for key, prop in (("known", "123"), ("other", "456")):
        add_map(db, key, prop, "synced", now.isoformat())
        row = db.query(Beds24BookingMap).filter_by(beds24_booking_id=key).one()
        row.beds24_check_in = day.isoformat()
        row.beds24_check_out = (day + timedelta(days=1)).isoformat()
        row.beds24_room_name = "Garden Suite"
        row.beds24_unit_name = "Room 5"
        row.beds24_num_adult = 2
        row.beds24_num_child = 1
        row.beds24_total_balance = 450
        row.raw_snapshot = json.dumps({"status": "confirmed", "totalBalance": 450, "currency": "PHP", "email": "secret@example.test"})
    db.commit()
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    result = response.json()
    assert result["complete_manifest_verified"] is False
    assert len(result["rows"]) == 1
    assert result["rows"][0]["guest_count"] == 3
    assert result["rows"][0]["unit_name"] == "Room 5"
    assert result["rows"][0]["mirrored_balance_php"] == "450.00"
    assert "secret" not in response.text and '"other"' not in response.text
    assert client.get(path, headers={**headers, "X-Forwarded-For": "127.0.0.1"}).status_code == 404
    row = db.query(Beds24BookingMap).filter_by(beds24_booking_id="known").one()
    row.raw_snapshot = '{"status":"unknown future status","currency":"PHP","totalBalance":450}'
    db.commit()
    assert client.get(path, headers=headers).json()["rows"] == []


def test_mirror_list_explicit_link_matching_and_multi_unit_conflict(context, monkeypatch):
    import json
    from zoneinfo import ZoneInfo
    from app.models.entities import Room, RoomType, SystemSetting
    db, client = context
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED", "true")
    now = datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo("Asia/Manila")).date()
    typ = RoomType(code="SYNTH", name="Garden Suite")
    db.add(typ)
    db.flush()
    a, b = Room(room_no="501", name="Room 501", room_type_id=typ.id), Room(room_no="502", name="Room 502", room_type_id=typ.id)
    db.add_all([a, b])
    db.flush()
    setting = SystemSetting(key="integrations", value_json="{}")
    db.add(setting)
    db.commit()
    def configure(room=None, unit=None):
        setting.value_json = json.dumps({"beds24":{"room_map_by_room_id":room or {}, "room_map_by_unit_id":unit or {}}})
        db.commit()
    def create(key, prop, rid, uid, *, current=True):
        add_map(db, key, prop, "synced", now.isoformat())
        row = db.query(Beds24BookingMap).filter_by(beds24_booking_id=key).one()
        row.beds24_room_id, row.beds24_unit_id = rid, uid
        row.beds24_check_in = (today if current else today - timedelta(days=10)).isoformat()
        row.beds24_check_out = (today+timedelta(days=1) if current else today-timedelta(days=9)).isoformat()
        row.raw_snapshot = '{"status":"confirmed"}'
        row.local_booking.room_id = a.id
        row.local_booking.room_name = "STALE FREE TEXT"
        db.commit()
        return row
    row = create("current-1", "123", "99", "900")
    def view():
        resp=client.get("/booking-mirror-list",headers={"X-Reception-Booking-Key":KEY})
        assert resp.status_code == 200
        assert len(resp.json()["rows"]) == 1
        assert "STALE FREE TEXT" not in resp.text and "Room 502" not in resp.text
        v=resp.json()["rows"][0]
        return v["room_name"], v["unit_name"]
    assert view() == ("Beds24 room/type ID 99",None)
    configure({"99":a.id})
    assert view() == ("Room 501",None)
    configure({"99":a.id},{"900":a.id})
    assert view() == ("Garden Suite","Room 501")
    configure({"99":a.id},{"900":b.id})
    assert view() == ("Beds24 room/type ID 99",None)
    configure({"99":a.id})
    create("history-multi","123","99","901",current=False)
    assert view() == ("Beds24 room/type ID 99",None)
    configure({"99":a.id},{"900":a.id})
    assert view() == ("Garden Suite","Room 501")
    create("history-reused","456","100","900",current=False)
    assert view() == ("Beds24 room/type ID 99",None)
    configure({"99":b.id})
    assert view() == ("Beds24 room/type ID 99",None)
    configure({"99":a.id})
    create("history-room-reused","456","99",None,current=False)
    assert view() == ("Beds24 room/type ID 99",None)
    configure({"99":a.id},{"900":a.id})
    a.is_active = False
    db.commit()
    assert view() == ("Beds24 room/type ID 99",None)


def test_private_accounting_folio_details_opt_in_scope_single_ledger_and_currency(context, monkeypatch):
    import json
    from zoneinfo import ZoneInfo
    from app.models.entities import BookingFolio, BookingFolioLine
    from app.services.guest_service import folio_balance_summary
    db, client = context
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED", "true")
    now = datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo("Asia/Manila")).date()
    add_map(db, "local-ledger", "123", "synced", now.isoformat())
    add_map(db, "other-property", "456", "synced", now.isoformat())
    for row in db.query(Beds24BookingMap).all():
        row.beds24_check_in = day.isoformat()
        row.beds24_check_out = (day + timedelta(days=1)).isoformat()
        row.local_booking.status = "confirmed"
        row.raw_snapshot = '{"status":"confirmed"}'
    booking = db.query(Beds24BookingMap).filter_by(beds24_booking_id="local-ledger").one().local_booking
    folio = BookingFolio(booking_id=booking.id, folio_no="FICT-1")
    db.add(folio)
    db.flush()
    db.add_all([
        BookingFolioLine(folio_id=folio.id, line_type="room_charge", amount=1500, description="PRIVATE LINE"),
        BookingFolioLine(folio_id=folio.id, line_type="payment", amount=800),
        BookingFolioLine(folio_id=folio.id, line_type="refund", amount=50),
    ])
    db.commit()
    def read():
        resp = client.get("/booking-mirror-list", headers={"X-Reception-Booking-Key":KEY})
        assert resp.status_code == 200
        assert "PRIVATE LINE" not in resp.text and "other-property" not in resp.text
        assert len(resp.json()["rows"]) == 1
        return resp.json()["rows"][0]
    assert "accounting_folio_balance_php" not in read()
    monkeypatch.setenv("ACCOUNTING_RECEPTION_FOLIO_DETAILS_ENABLED", "true")
    monkeypatch.setattr(reception_booking_source, "load_system_settings", lambda db: {"general":{"currency":"PHP"}})
    result = read()
    assert result["accounting_booking_ref"] == f"BOOK-{booking.id}"
    assert result["accounting_status"] == "confirmed"
    assert result["mirrored_balance_php"] is None
    assert result["accounting_folio_balance_php"] == "750.00"
    assert float(result["accounting_folio_balance_php"]) == folio_balance_summary(folio)["balance"]
    assert client.get("/booking-mirror-list").status_code == 401
    assert client.get("/booking-mirror-list", headers={"X-Reception-Booking-Key":KEY,"X-Forwarded-For":"127.0.0.1"}).status_code == 404
    mapping = db.query(Beds24BookingMap).filter_by(beds24_booking_id="local-ledger").one()
    mapping.raw_snapshot = json.dumps({"status":"confirmed", "currency":"USD"})
    db.commit()
    assert read()["accounting_folio_balance_php"] is None
    mapping.raw_snapshot = '{"status":"confirmed"}'
    db.commit()
    monkeypatch.setattr(reception_booking_source, "load_system_settings", lambda db: {"general":{"currency":"USD"}})
    assert read()["accounting_folio_balance_php"] is None
    monkeypatch.setattr(reception_booking_source, "load_system_settings", lambda db: {"general":{"currency":"PHP"}})
    db.add(BookingFolio(booking_id=booking.id, folio_no="FICT-2"))
    db.commit()
    assert read()["accounting_folio_balance_php"] is None


def test_beds24_host_link_id_only_for_exact_private_linked_numeric_source(context, monkeypatch):
    from zoneinfo import ZoneInfo
    db, client = context
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED", "true")
    now = datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo("Asia/Manila")).date()
    for ident, prop in (("987654321", "123"), ("987654322", "456"), ("987654323", "123")):
        add_map(db, ident, prop, "synced", now.isoformat())
    for row in db.query(Beds24BookingMap).all():
        row.beds24_check_in = day.isoformat()
        row.beds24_check_out = (day + timedelta(days=1)).isoformat()
        row.local_booking.status = "confirmed"
        row.raw_snapshot = '{"status":"confirmed","id":987654321,"viewBooking":"https://example.invalid/private"}'
    good = db.query(Beds24BookingMap).filter_by(beds24_booking_id="987654321").one()
    bad = db.query(Beds24BookingMap).filter_by(beds24_booking_id="987654323").one()
    bad.raw_snapshot = '{"status":"confirmed","id":987654999}'
    db.commit()

    def rows():
        response = client.get("/booking-mirror-list", headers={"X-Reception-Booking-Key":KEY})
        assert response.status_code == 200, response.text
        assert "987654322" not in response.text and "example.invalid" not in response.text
        assert len(response.json()["rows"]) == 2
        return response.json()["rows"]

    assert all("beds24_booking_id" not in row for row in rows())
    monkeypatch.setenv("ACCOUNTING_RECEPTION_FOLIO_DETAILS_ENABLED", "true")
    monkeypatch.setattr(reception_booking_source, "load_system_settings", lambda db: {"general":{"currency":"PHP"}})
    by_ref = {row["accounting_booking_ref"]:row for row in rows()}
    assert by_ref[f"BOOK-{good.local_booking_id}"]["beds24_booking_id"] == "987654321"
    assert by_ref[f"BOOK-{bad.local_booking_id}"]["beds24_booking_id"] is None
    assert client.get("/booking-mirror-list").status_code == 401



def test_certified_property_room_unit_cache_reuses_existing_active_mapping(context, monkeypatch):
    """End-to-end private projection with reused unit 1, virtual and stale proof."""
    from zoneinfo import ZoneInfo
    import json
    from app.models.entities import Room, RoomType, SystemSetting
    from app.services.reception_room_catalog import CACHE_KEY, project_catalog
    from app.services.beds24_service import load_beds24_settings
    from test_reception_room_catalog import product, response
    db, client = context
    monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED","true")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED","true")
    now = datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo("Asia/Manila")).date()
    typ = RoomType(code="CACHED",name="Fictional category")
    db.add(typ)
    db.flush()
    rooms = [Room(room_no=str(n),name=f"Fictional mapped {n}",room_type_id=typ.id) for n in (101,102,103)]
    db.add_all(rooms)
    db.flush()
    mapping = {"11":rooms[0].id,"12":rooms[1].id,"13":rooms[2].id}
    setting = SystemSetting(key="integrations",value_json=json.dumps({"beds24":{
        "enabled":True,"room_map_by_room_id":mapping,"room_map_by_unit_id":{}}}))
    db.add(setting)
    db.commit()
    for source, local in zip((11,12,13), rooms):
        add_map(db,f"fixture-{source}","123","synced",now.isoformat())
        record=db.query(Beds24BookingMap).filter_by(beds24_booking_id=f"fixture-{source}").one()
        record.beds24_room_id=str(source)
        record.beds24_unit_id="1"
        record.beds24_check_in=day.isoformat()
        record.beds24_check_out=(day+timedelta(days=1)).isoformat()
        record.raw_snapshot=json.dumps({"status":"confirmed","roomQty":1})
        record.local_booking.room_id=local.id
        record.local_booking.room_name="UNTRUSTED stale free text"
    db.commit()
    cfg=load_beds24_settings(db)
    payload=response(product(11,deps=(12,13),logic="allRoomsAvailable"),
                     product(12,deps=(11,13),logic="allRoomsAvailable"),
                     product(13,deps=(11,12),logic="allRoomsAvailable"))
    evidence=project_catalog(payload,"123",cfg,{r.id for r in rooms},virtual_rooms=("13",),
                             dependency_physical_rooms=("11","12"),now=now)
    cache=SystemSetting(key=CACHE_KEY,value_json=json.dumps(evidence))
    db.add(cache)
    db.commit()

    def get():
        value=client.get("/booking-mirror-list",headers={"X-Reception-Booking-Key":KEY})
        assert value.status_code==200
        assert "UNTRUSTED" not in value.text and "map_fingerprint" not in value.text
        return value.json()["rows"]

    rows=get()
    assert {r["unit_name"] for r in rows}=={rooms[0].name,rooms[1].name,None}
    assert next(r for r in rows if r["unit_name"] is None)["room_name"]==rooms[2].name
    # Changed source allocation and inactive local room fail closed at read time.
    first=db.query(Beds24BookingMap).filter_by(beds24_booking_id="fixture-11").one()
    first.beds24_unit_id="2"
    rooms[1].is_active=False
    db.commit()
    assert all(r["unit_name"] is None for r in get())
    first.beds24_unit_id="1"
    rooms[1].is_active=True
    evidence["verified_at"]=(now-timedelta(days=2)).isoformat()
    cache.value_json=json.dumps(evidence)
    db.commit()
    assert all(r["unit_name"] is None for r in get())
    evidence["verified_at"]=now.isoformat()
    cache.value_json=json.dumps(evidence)
    # Change owner mapping after certification; no silent reuse.
    setting.value_json=json.dumps({"beds24":{"enabled":True,"room_map_by_room_id":{"11":rooms[1].id,"12":rooms[0].id,"13":rooms[2].id}}})
    db.commit()
    assert all(r["unit_name"] is None for r in get())
