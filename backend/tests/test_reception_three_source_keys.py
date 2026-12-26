"""All three Reception source credentials are isolated and use actual routes."""
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import api_router, reception_booking_schedule
from app.core.business_clock import business_today
from app.db.database import Base, get_db
from app.models.entities import CashReconciliation, FinancialAccount

CASH = "/api/integrations/reception/daily-cash"
SUMMARY = "/api/integrations/reception/daily-drawer-summary"
EVIDENCE = "/api/integrations/reception/booking-source-evidence"
SCHEDULE = "/api/integrations/reception/booking-schedule"
CASH_KEY = "fictional-cash-key-9gbpmw5j2ah7qa878hf"
EVIDENCE_KEY = "fictional-booking-key-7ds6kph5n8r1z3q"
SCHEDULE_KEY = "fictional-schedule-key-3ny8kp93jfs9ekrh"
SOURCE_TOKEN = "fictional-provider-access-token-never-used"


def test_three_source_keys_and_token_are_mutually_exclusive(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            account = FinancialAccount(name="Fictional Reception", code="DRW-RECEPTION",
                                       account_type="cash_drawer", currency="PHP", is_active=True)
            db.add(account)
            db.flush()
            day = business_today()
            db.add(CashReconciliation(financial_account_id=account.id, reconciliation_date=day,
                                      shift_name="day", opening_balance=0, expected_in=0, expected_out=0,
                                      expected_closing=0, actual_counted=0, variance=0, status="closed",
                                      closed_at=day, locked_at=day))
            db.commit()
            monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ENABLED", "true")
            monkeypatch.setenv("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED", "true")
            monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_KEY", CASH_KEY)
            monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID", str(account.id))
            monkeypatch.delenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE", raising=False)
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_ENABLED", "true")
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", EVIDENCE_KEY)
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", "123")
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_ENABLED", "true")
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY", SCHEDULE_KEY)
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN", SOURCE_TOKEN)
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_ID", "123")
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE", "Asia/Manila")
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE_VERIFIED", "true")
            calls = []

            def fake_schedule(token, property_id):
                calls.append((token, property_id))
                now = datetime.now(timezone.utc).isoformat()
                return {"business_date": business_today(), "timezone": "Asia/Manila", "property_scope_id": property_id,
                        "coverage": "validated_paginated_scheduled_booking_groups",
                        "source_read_started_at": now, "source_read_finished_at": now,
                        "scheduled_arrival_booking_groups": 0, "scheduled_checkout_booking_groups": 0,
                        "scheduled_overnight_booking_groups": 0, "actual_arrival_booking_groups": None,
                        "actual_checkout_booking_groups": None, "actual_in_house_guest_count": None}
            monkeypatch.setattr(reception_booking_schedule, "read_schedule_counts", fake_schedule)
            app = FastAPI()
            app.include_router(api_router, prefix="/api")
            app.dependency_overrides[get_db] = lambda: db
            with TestClient(app, client=("127.0.0.1", 50000)) as client:
                cash = {"X-Reception-Cash-Key": CASH_KEY}
                booking = {"X-Reception-Booking-Key": EVIDENCE_KEY}
                schedule = {"X-Reception-Schedule-Key": SCHEDULE_KEY}
                assert client.get(CASH, headers=cash).status_code == 200
                assert client.get(SUMMARY, headers=cash).status_code == 200
                assert client.get(EVIDENCE, headers=booking).status_code == 200
                schedule_response = client.get(SCHEDULE, headers=schedule)
                assert schedule_response.status_code == 200
                assert schedule_response.json()["property_scope_id"] == 123
                assert calls == [(SOURCE_TOKEN, 123)]
                assert client.get(SCHEDULE, headers={"X-Reception-Schedule-Key": CASH_KEY}).status_code == 401
                assert client.get(SCHEDULE, headers={"X-Reception-Schedule-Key": EVIDENCE_KEY}).status_code == 401
                for name in ("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY",
                             "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN"):
                    for conflicting, path, headers, unaffected, unaffected_headers in (
                        (CASH_KEY, SUMMARY, cash, EVIDENCE, booking),
                        (EVIDENCE_KEY, EVIDENCE, booking, SUMMARY, cash),
                    ):
                        with monkeypatch.context() as m:
                            m.setenv(name, " " + conflicting + " ")
                            assert client.get(path, headers=headers).status_code == 503
                            assert client.get(CASH, headers=cash).status_code == (503 if conflicting == CASH_KEY else 200)
                            supplied = conflicting if name.endswith("_KEY") else SCHEDULE_KEY
                            response = client.get(SCHEDULE, headers={"X-Reception-Schedule-Key": supplied})
                            assert response.status_code == 503
                            assert "no-store" in response.headers["cache-control"]
                            assert client.get(unaffected, headers=unaffected_headers).status_code == 200
                with monkeypatch.context() as m:
                    m.setenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN", SCHEDULE_KEY)
                    assert client.get(SCHEDULE, headers=schedule).status_code == 503
                assert calls == [(SOURCE_TOKEN, 123)]
    finally:
        engine.dispose()
