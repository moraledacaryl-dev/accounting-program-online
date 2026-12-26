"""Both Reception read views use the real API router and independent keys."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import api_router
from app.core.business_clock import business_today
from app.db.database import Base, get_db
from app.models.entities import CashReconciliation, FinancialAccount

CASH = "/api/integrations/reception/daily-cash"
SUMMARY = "/api/integrations/reception/daily-drawer-summary"
EVIDENCE = "/api/integrations/reception/booking-source-evidence"
CASH_KEY = "fictional-cash-key-9gbpmw5j2ah7qa878hf"
BOOKING_KEY = "fictional-booking-key-7ds6kph5n8r1z3q"


def test_both_read_routes_are_registered_and_isolated(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            account = FinancialAccount(name="Fictional Reception", code="DRW-RECEPTION",
                                       account_type="cash_drawer", currency="PHP", is_active=True,
                                       opening_balance=0)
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
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", BOOKING_KEY)
            monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", "123")
            app = FastAPI()
            app.include_router(api_router, prefix="/api")
            app.dependency_overrides[get_db] = lambda: db
            with TestClient(app, client=("127.0.0.1", 50000)) as client:
                cash_headers = {"X-Reception-Cash-Key": CASH_KEY}
                booking_headers = {"X-Reception-Booking-Key": BOOKING_KEY}
                closed = client.get(CASH, headers=cash_headers)
                summary = client.get(SUMMARY, headers=cash_headers)
                evidence = client.get(EVIDENCE, headers=booking_headers)
                assert closed.status_code == summary.status_code == evidence.status_code == 200
                assert closed.json()["counted_cash"] == summary.json()["counted_cash"] == "0.0000"
                assert evidence.json()["coverage"] == "partial_mirror_evidence"
                assert evidence.json()["source_heartbeat_at"] is None
                assert evidence.json()["complete_manifest_verified"] is False
                assert client.get(CASH, headers={"X-Reception-Cash-Key": BOOKING_KEY}).status_code == 401
                assert client.get(SUMMARY, headers={"X-Reception-Cash-Key": BOOKING_KEY}).status_code == 401
                assert client.get(EVIDENCE, headers={"X-Reception-Booking-Key": CASH_KEY}).status_code == 401

                # Reusing either key, including surrounding whitespace, disables
                # both projections. No other integration credentials are accepted.
                monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", " " + CASH_KEY + " ")
                for path, headers in [(CASH, cash_headers), (SUMMARY, cash_headers),
                                      (EVIDENCE, {"X-Reception-Booking-Key": CASH_KEY})]:
                    response = client.get(path, headers=headers)
                    assert response.status_code == 503
                    assert "no-store" in response.headers["cache-control"]
                monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", BOOKING_KEY)
                monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_KEY", " " + BOOKING_KEY + " ")
                for path, headers in [(CASH, {"X-Reception-Cash-Key": BOOKING_KEY}),
                                      (SUMMARY, {"X-Reception-Cash-Key": BOOKING_KEY}),
                                      (EVIDENCE, booking_headers)]:
                    assert client.get(path, headers=headers).status_code == 503
            assert db.query(CashReconciliation).count() == 1
            assert db.query(FinancialAccount).count() == 1
    finally:
        engine.dispose()
