from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import api_router
from app.api import reception_cash
from app.core.business_clock import business_today
from app.db.database import Base, get_db
from app.models.entities import AccountTransfer, CashReconciliation, FinancialAccount, MoneyTransaction

KEY = "a9b8c7d6e5f4g3h2j1k0m9n8p7q6r5s4"
HEADERS = {"X-Reception-Cash-Key": KEY}
CASH = "/api/integrations/reception/daily-cash"
SUMMARY = "/api/integrations/reception/daily-drawer-summary"


@pytest.fixture
def ctx(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        account = FinancialAccount(name="Fictional drawer", code="DRW-RECEPTION",
                                   account_type="cash_drawer", currency="PHP", is_active=True,
                                   opening_balance=100)
        db.add(account)
        db.commit()
        monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ENABLED", "true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED", "true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_KEY", KEY)
        monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID", str(account.id))
        monkeypatch.delenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE", raising=False)
        app = FastAPI()
        app.include_router(api_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            yield db, account, client
    engine.dispose()


def closed_row(account, **kw):
    day = business_today()
    fields = dict(financial_account_id=account.id, reconciliation_date=day, shift_name="day",
                  status="closed", opening_balance=100, expected_in=25, expected_out=3,
                  expected_closing=122, actual_counted=120, variance=-2,
                  closed_at=day, locked_at=day, notes="owner private")
    return CashReconciliation(**{**fields, **kw})


def test_fail_closed_and_minimal_view(ctx, monkeypatch):
    db, account, client = ctx
    assert client.get(CASH).status_code == 401
    wrong = client.get(CASH, headers={"X-Reception-Cash-Key": "wrong"})
    assert wrong.status_code == 401
    assert wrong.headers["cache-control"] == "no-store"
    assert client.get(CASH, headers=HEADERS).status_code == 503
    row = closed_row(account, status="counted", closed_at=None, locked_at=None)
    db.add(row)
    db.commit()
    assert client.get(CASH, headers=HEADERS).status_code == 503
    row.status = "closed"
    row.closed_at = row.locked_at = business_today()
    db.commit()
    result = client.get(CASH, headers=HEADERS)
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    data = result.json()
    assert set(data) == {"business_date", "currency", "opening_ledger", "counted_cash", "variance", "source_updated_at", "retrieved_at"}
    assert (data["opening_ledger"], data["counted_cash"], data["variance"]) == ("100.0000", "120.0000", "-2.0000")
    assert datetime.fromisoformat(data["source_updated_at"]).tzinfo is not None
    db.add(closed_row(account, shift_name="night"))
    db.commit()
    assert client.get(CASH, headers=HEADERS).status_code == 503
    monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ENABLED", "false")
    assert client.get(CASH, headers=HEADERS).status_code == 503


@pytest.mark.parametrize("variable,value", [
    ("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID", "9" * 10000),
    ("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID", "²"),
    ("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID", "2147483648"),
    ("ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE", "DRW-CAFE"),
    ("ACCOUNTING_RECEPTION_CASH_KEY", "replace-with-a-real-reception-service-key"),
    ("ACCOUNTING_RECEPTION_CASH_KEY", "short"),
])
def test_invalid_configuration_is_503_and_not_cached(ctx, monkeypatch, variable, value):
    _, _, client = ctx
    monkeypatch.setenv(variable, value)
    for path in (CASH, SUMMARY):
        result = client.get(path, headers=HEADERS)
        assert result.status_code == 503
        assert result.headers["cache-control"] == "no-store"


def test_reused_secret_and_flags_fail_closed_independently(ctx, monkeypatch):
    _, _, client = ctx
    monkeypatch.setattr(reception_cash.settings, "operations_integration_key", KEY)
    assert client.get(CASH, headers=HEADERS).status_code == 503
    assert client.get(SUMMARY, headers=HEADERS).status_code == 503
    monkeypatch.setattr(reception_cash.settings, "operations_integration_key", "")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED", "false")
    assert client.get(SUMMARY, headers=HEADERS).status_code == 503
    monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ENABLED", "false")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED", "true")
    assert client.get(CASH, headers=HEADERS).status_code == 503
    assert client.get(SUMMARY, headers=HEADERS).status_code == 200


@pytest.mark.parametrize("attribute,value", [
    ("account_type", "bank"), ("currency", "USD"), ("is_active", False),
    ("code", "DRW-BAR"),
])
def test_wrong_drawer_fails_closed(ctx, attribute, value):
    db, account, client = ctx
    setattr(account, attribute, value)
    db.commit()
    for path in (CASH, SUMMARY):
        assert client.get(path, headers=HEADERS).status_code == 503


@pytest.mark.parametrize("fields", [
    {"actual_counted": -1, "variance": -123},
    {"variance": 999},
    {"expected_closing": 999, "variance": -879},
    {"closed_at": None},
    {"locked_at": "invalid"},
    {"updated_at": datetime.now(timezone.utc) + timedelta(days=1)},
])
def test_invalid_closed_snapshot_is_held(ctx, fields):
    db, account, client = ctx
    db.add(closed_row(account, **fields))
    db.commit()
    assert client.get(CASH, headers=HEADERS).status_code == 503
    result = client.get(SUMMARY, headers=HEADERS)
    assert result.status_code == 200
    assert result.json()["reconciliation_status"] == "unavailable"
    assert result.json()["counted_cash"] is None
    assert result.json()["variance"] is None
    assert result.json()["source_updated_at"] is None


def test_drawer_day_summary_matches_ledger_and_never_posts_or_reveals_details(ctx):
    db, account, client = ctx
    day = date.fromisoformat(business_today())
    yesterday, tomorrow = (day - timedelta(days=1)).isoformat(), (day + timedelta(days=1)).isoformat()
    day = day.isoformat()
    bank = FinancialAccount(name="Private owner bank", code="BANK-PRIVATE", account_type="bank",
                            currency="PHP", is_active=True, opening_balance=99999)
    db.add(bank)
    db.flush()

    def tx(direction, amount, when=day, status="posted", account_id=None, **fields):
        row = MoneyTransaction(financial_account_id=account_id or account.id, transaction_date=when,
                               direction=direction, amount=amount, status=status,
                               notes="Never expose this note", counterparty_name="Private person",
                               payment_method="Cash", **fields)
        db.add(row)
        db.flush()
        return row

    def transfer(source, destination, amount, when=day, status="posted"):
        db.add(AccountTransfer(from_account_id=source.id, to_account_id=destination.id,
                               amount=amount, transfer_date=when, status=status,
                               notes="Private recipient"))

    tx("in", 20, yesterday)
    tx("out", 5, yesterday)
    transfer(bank, account, 15, yesterday)
    transfer(account, bank, 10, yesterday)
    tx("in", 50)
    tx("in", 10, status="approved")
    original = tx("in", 7, status="reversed", is_reversed=True, posted_at=day)
    tx("out", 7, reversed_from_id=original.id)
    tx("out", 5)
    tx("in", 1000, status="draft")
    tx("out", 2000, status="pending_approval")
    tx("in", 3000, status="cancelled")
    tx("in", 2000, account_id=bank.id)
    tx("in", 999, tomorrow)
    transfer(bank, account, 3)
    transfer(account, bank, 8)
    transfer(account, bank, 500, status="draft")
    db.commit()
    counts = (db.query(MoneyTransaction).count(), db.query(AccountTransfer).count(),
              db.query(CashReconciliation).count())

    # Query parameters cannot broaden the configured drawer or business date.
    assert client.get(SUMMARY).status_code == 401
    result = client.get(SUMMARY, headers=HEADERS, params={"account_id": bank.id, "date": yesterday})
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    data = result.json()
    assert set(data) == {"business_date", "currency", "opening_ledger", "money_in", "money_out",
                         "transfer_in", "transfer_out", "expected_cash", "reconciliation_status",
                         "counted_cash", "variance", "source_updated_at", "retrieved_at"}
    assert {k:data[k] for k in ("opening_ledger", "money_in", "money_out", "transfer_in",
                               "transfer_out", "expected_cash")} == {
        "opening_ledger": "120.0000", "money_in": "67.0000", "money_out": "12.0000",
        "transfer_in": "3.0000", "transfer_out": "8.0000", "expected_cash": "170.0000"}
    assert data["business_date"] == day
    assert data["currency"] == "PHP"
    assert data["reconciliation_status"] == "missing"
    assert data["counted_cash"] is None
    assert client.post(SUMMARY, headers=HEADERS, json={}).status_code == 405
    assert counts == (db.query(MoneyTransaction).count(), db.query(AccountTransfer).count(),
                      db.query(CashReconciliation).count())

    # The summary only surfaces a closed physical count if the snapshot still
    # agrees with the underlying daily ledger; it never sums shift rows.
    row = closed_row(account, opening_balance=120, expected_in=70, expected_out=20,
                     expected_closing=170, actual_counted=168, variance=-2)
    db.add(row)
    db.commit()
    data = client.get(SUMMARY, headers=HEADERS).json()
    assert data["reconciliation_status"] == "closed"
    assert data["counted_cash"] == "168.0000" and data["variance"] == "-2.0000"
    db.add(closed_row(account, shift_name="night"))
    db.commit()
    data = client.get(SUMMARY, headers=HEADERS).json()
    assert data["reconciliation_status"] == "ambiguous"
    assert data["counted_cash"] is None
    assert Decimal(data["expected_cash"]) == Decimal("170")


def test_zero_is_distinct_from_not_counted_and_ledger_drift_is_held(ctx):
    db, account, client = ctx
    account.opening_balance = 0
    db.add(closed_row(account, opening_balance=0, expected_in=0, expected_out=0,
                      expected_closing=0, actual_counted=0, variance=0))
    db.commit()
    data = client.get(SUMMARY, headers=HEADERS).json()
    assert data["counted_cash"] == "0.0000" and data["variance"] == "0.0000"
    # Simulate a historically inconsistent import bypassing the normal writer.
    db.add(MoneyTransaction(financial_account_id=account.id, transaction_date=business_today(),
                            direction="in", amount=1, status="posted"))
    db.commit()
    data = client.get(SUMMARY, headers=HEADERS).json()
    assert data["expected_cash"] == "1.0000"
    assert data["reconciliation_status"] == "unavailable"
    assert data["counted_cash"] is None


def test_undated_posted_effect_is_not_a_silent_zero(ctx):
    db, account, client = ctx
    db.add(MoneyTransaction(financial_account_id=account.id, transaction_date=None,
                            direction="in", amount=30, status="posted"))
    db.commit()
    response = client.get(SUMMARY, headers=HEADERS)
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("kind", ["transaction", "transfer"])
@pytest.mark.parametrize("bad_date", ["2026-AB-01", "2026-00-01", "2026-04-31", "2026-02-29",
                                       "1900-02-29", "0000-01-01", "2099-13-01"])
def test_impossible_posted_date_holds_drawer_summary(ctx, kind, bad_date):
    db, account, client = ctx
    bank = FinancialAccount(name="Fictional bank", code="FICT-DATE-BANK", account_type="bank", currency="PHP")
    db.add(bank); db.flush()
    if kind == "transaction":
        row = MoneyTransaction(financial_account_id=account.id, transaction_date=bad_date,
                               direction="in", amount=30, status="posted")
    else:
        row = AccountTransfer(from_account_id=bank.id, to_account_id=account.id,
                              transfer_date=bad_date, amount=30, status="posted")
    db.add(row); db.commit()
    result = client.get(SUMMARY, headers=HEADERS)
    assert result.status_code == 503 and result.headers["cache-control"] == "no-store"
    # The ledger's actual date is not guessed or rewritten by this read.
    assert (row.transaction_date if kind == "transaction" else row.transfer_date) == bad_date
    row.status = "draft"; db.commit()
    assert client.get(SUMMARY, headers=HEADERS).status_code == 200


def test_valid_leap_dates_and_unrelated_invalid_rows_do_not_hold_drawer(ctx):
    db, account, client = ctx
    bank = FinancialAccount(name="Fictional bank", code="FICT-DATE-BANK", account_type="bank", currency="PHP")
    db.add(bank); db.flush()
    db.add_all([
        MoneyTransaction(financial_account_id=account.id, transaction_date="2000-02-29",
                         direction="in", amount=30, status="posted"),
        AccountTransfer(from_account_id=bank.id, to_account_id=account.id,
                        transfer_date="2024-02-29", amount=20, status="posted"),
        MoneyTransaction(financial_account_id=bank.id, transaction_date="2026-04-31",
                         direction="in", amount=999, status="posted"),
    ])
    db.commit()
    result = client.get(SUMMARY, headers=HEADERS)
    assert result.status_code == 200, result.text
    assert result.json()["opening_ledger"] == "150.0000"


def test_named_browser_drawer_view_is_separately_gated_and_never_writes(ctx, monkeypatch):
    from types import SimpleNamespace
    from app.api.deps import get_current_user
    from app.api.reception_transactions import allowed_user_ids
    db, account, client = ctx
    path = "/api/reception-transactions/daily-drawer-summary"
    monkeypatch.delenv("ACCOUNTING_RECEPTION_BROWSER_ENABLED", raising=False)
    assert client.get(path).status_code == 401
    user = SimpleNamespace(id=123, username="fictional-reception", is_active=True, must_change_password=False)
    client.app.dependency_overrides[get_current_user] = lambda: user
    try:
        assert client.get(path).status_code == 403
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BROWSER_ENABLED", "true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BROWSER_USER_IDS", "124")
        assert client.get(path).status_code == 403
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BROWSER_USER_IDS", "123,123")
        assert client.get(path).status_code == 403
        assert allowed_user_ids("001,123") == set()
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BROWSER_USER_IDS", "123")
        before = (db.query(MoneyTransaction).count(), db.query(AccountTransfer).count(),
                  db.query(CashReconciliation).count())
        result = client.get(path, params={"account_id": account.id + 1, "date": "2000-01-01"})
        assert result.status_code == 200, result.text
        assert result.headers["cache-control"] == "no-store"
        expected = client.get(SUMMARY, headers=HEADERS).json()
        assert {key: value for key, value in result.json().items() if key != "retrieved_at"} == {
            key: value for key, value in expected.items() if key != "retrieved_at"}
        assert result.json()["business_date"] == business_today()
        assert client.post(path, json={}).status_code == 405
        assert before == (db.query(MoneyTransaction).count(), db.query(AccountTransfer).count(),
                          db.query(CashReconciliation).count())
        user.is_active = False
        assert client.get(path).status_code == 403
        user.is_active = True
        user.must_change_password = True
        assert client.get(path).status_code == 403
        user.must_change_password = False
        monkeypatch.setenv("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED", "false")
        assert client.get(path).status_code == 503
    finally:
        client.app.dependency_overrides.pop(get_current_user, None)
