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
