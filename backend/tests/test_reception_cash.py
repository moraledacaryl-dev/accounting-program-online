import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import reception_cash
from app.core.business_clock import business_today
from app.db.database import Base, get_db
from app.models.entities import CashReconciliation, FinancialAccount

KEY = "a9b8c7d6e5f4g3h2j1k0m9n8p7q6r5s4"


@pytest.fixture
def ctx(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        account = FinancialAccount(name="Fixture drawer", code="FIX", account_type="cash_drawer", currency="PHP", is_active=True)
        db.add(account)
        db.commit()
        monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ENABLED", "true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_KEY", KEY)
        monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID", str(account.id))
        app = FastAPI()
        app.include_router(reception_cash.router)
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as client:
            yield db, account, client
    engine.dispose()


def test_fail_closed_and_minimal_view(ctx, monkeypatch):
    db, account, client = ctx
    headers = {"X-Reception-Cash-Key": KEY}
    assert client.get("/daily-cash").status_code == 401
    assert client.get("/daily-cash", headers={"X-Reception-Cash-Key": "wrong"}).status_code == 401
    assert client.get("/daily-cash", headers=headers).status_code == 503
    row = CashReconciliation(financial_account_id=account.id, reconciliation_date=business_today(),
                             shift_name="day", status="counted", opening_balance=100,
                             actual_counted=120, variance=-2, notes="private")
    db.add(row)
    db.commit()
    assert client.get("/daily-cash", headers=headers).status_code == 503
    row.status = "closed"
    db.commit()
    result = client.get("/daily-cash", headers=headers)
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    data = result.json()
    assert set(data) == {"business_date", "currency", "opening_ledger", "counted_cash", "variance", "source_updated_at", "retrieved_at"}
    assert (data["opening_ledger"], data["counted_cash"], data["variance"]) == ("100.0000", "120.0000", "-2.0000")
    db.add(CashReconciliation(financial_account_id=account.id, reconciliation_date=business_today(), shift_name="night", status="closed"))
    db.commit()
    assert client.get("/daily-cash", headers=headers).status_code == 503
    account.account_type = "bank"
    db.commit()
    assert client.get("/daily-cash", headers=headers).status_code == 503
    monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ENABLED", "false")
    assert client.get("/daily-cash", headers=headers).status_code == 503
