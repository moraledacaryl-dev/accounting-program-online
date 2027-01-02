"""Default-off, read-only Reception views of one explicitly configured drawer.

The server-to-server credential is not a browser or employee login. Operations
must separately authorize each named employee; neither route grants any general
Accounting permission or records a count, payment, or posting.
"""
import hmac
import os
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.core.business_clock import business_today
from app.core.settings import looks_like_placeholder_secret, settings
from app.db.database import get_db
from app.models.entities import AccountTransfer, CashReconciliation, FinancialAccount, MoneyTransaction
from app.services.cashflow_service import _cash_ledger_effect_filter

from app.api.reception_private import require_private_reception_peer

router = APIRouter(dependencies=[Depends(require_private_reception_peer)])
NO_STORE = {"Cache-Control": "no-store"}
SCALE = Decimal("0.0001")


def fail(status: int = 503, message: str = "Reception cash view is unavailable"):
    raise HTTPException(status, message, headers=NO_STORE)


def configured_scope(flag: str = "ACCOUNTING_RECEPTION_CASH_ENABLED"):
    key = os.getenv("ACCOUNTING_RECEPTION_CASH_KEY", "").strip()
    account_id = os.getenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID", "").strip()
    account_code = os.getenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE", "DRW-RECEPTION").strip()
    existing = {str(value or "").strip() for value in (
        settings.integration_receive_secret, settings.integration_secret, settings.integration_api_key,
        settings.integration_password, settings.secret_key, settings.operations_integration_key,
        settings.accounting_staff_purchase_key, os.getenv("ACCOUNTING_POS_BREAKFAST_KEY", ""),
        os.getenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", ""),
        os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY", ""),
        os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN", ""),
        os.getenv("ACCOUNTING_PARENT_POOL_PAYMENTS_KEY", ""),
    )}
    if (os.getenv(flag) != "true" or len(key) < 32 or not key.isascii() or
            not key.isprintable() or looks_like_placeholder_secret(key) or key in existing or
            not account_id.isascii() or not account_id.isdecimal() or len(account_id) > 10 or
            not 1 <= int(account_id) <= 2_147_483_647 or
            not account_code or len(account_code) > 80 or not account_code.isprintable()):
        fail(message="Reception cash view is not configured")
    return key, int(account_id), account_code


def authenticate(flag: str, supplied: str | None):
    key, account_id, account_code = configured_scope(flag)
    if not supplied or not supplied.isascii() or not hmac.compare_digest(key, supplied):
        fail(401, "Invalid service credential")
    return account_id, account_code


def scoped_account_conditions(account_id: int, account_code: str):
    # A second, human-verifiable identifier protects against an incorrect ID.
    return (FinancialAccount.id == account_id, FinancialAccount.code == account_code,
            FinancialAccount.is_active.is_(True), FinancialAccount.account_type == "cash_drawer",
            FinancialAccount.currency == "PHP")


def amount(value, *, nonnegative: bool = False) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        fail()
    try:
        result = Decimal(str(value))
        if not result.is_finite() or (nonnegative and result < 0):
            fail()
        return result.quantize(SCALE)
    except (InvalidOperation, ValueError):
        fail()


def source_time(value, now: datetime) -> str:
    if not isinstance(value, datetime):
        fail()
    # SQLite drops timezone information; server timestamps are UTC.
    instant = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    instant = instant.astimezone(timezone.utc)
    if instant > now:
        fail()
    return instant.isoformat()


def completed_snapshot(row: CashReconciliation, day: str, now: datetime):
    if row.status != "closed":
        fail()
    try:
        closed = date.fromisoformat(row.closed_at or "")
        locked = date.fromisoformat(row.locked_at or "")
    except (ValueError, TypeError):
        fail()
    if closed != locked or not date.fromisoformat(day) <= closed <= date.fromisoformat(business_today(now)):
        fail()
    opening = amount(row.opening_balance)
    money_in = amount(row.expected_in, nonnegative=True)
    money_out = amount(row.expected_out, nonnegative=True)
    expected = amount(row.expected_closing)
    counted = amount(row.actual_counted, nonnegative=True)
    variance = amount(row.variance)
    if opening + money_in - money_out != expected or counted - expected != variance:
        fail()
    return {
        "opening_ledger": str(opening), "counted_cash": str(counted), "variance": str(variance),
        "source_updated_at": source_time(row.updated_at, now),
    }, expected


@router.get("/daily-cash")
def daily_cash(response: Response, x_reception_cash_key: str | None = Header(None),
               db: Session = Depends(get_db)):
    response.headers.update(NO_STORE)
    account_id, account_code = authenticate("ACCOUNTING_RECEPTION_CASH_ENABLED", x_reception_cash_key)
    day = business_today()
    # Account and its reconciliations are read together, not from separate snapshots.
    rows = db.execute(
        select(FinancialAccount.id, CashReconciliation)
        .select_from(FinancialAccount)
        .outerjoin(CashReconciliation, and_(
            CashReconciliation.financial_account_id == FinancialAccount.id,
            CashReconciliation.reconciliation_date == day,
        ))
        .where(*scoped_account_conditions(account_id, account_code))
        .limit(2)
    ).all()
    now = datetime.now(timezone.utc)
    if len(rows) != 1 or rows[0][1] is None or business_today(now) != day:
        fail()
    snapshot, _expected = completed_snapshot(rows[0][1], day, now)
    return {"business_date": day, "currency": "PHP", **snapshot, "retrieved_at": now.isoformat()}


def sum_for(model, direction_filter, date_filter):
    return (select(func.coalesce(func.sum(model.amount), 0))
            .where(direction_filter, date_filter, _cash_ledger_effect_filter(model))
            .scalar_subquery())


def invalid_calendar_date(column):
    """Strict Gregorian YYYY-MM-DD, using portable SQL string operations."""
    digits = tuple(str(n) for n in range(10))
    year = func.substr(column, 1, 4)
    month = func.substr(column, 6, 2)
    day = func.substr(column, 9, 2)
    # No database date casts: malformed values must remain a controlled hold,
    # not a PostgreSQL conversion error or SQLite's date normalization.
    multiples_of_four = tuple(f"{n:02}" for n in range(0, 100, 4))
    century = func.substr(year, 1, 2)
    suffix = func.substr(year, 3, 2)
    leap = and_(suffix.in_(multiples_of_four), or_(suffix != "00", century.in_(multiples_of_four)))
    last_day = case(
        (month == "02", case((leap, "29"), else_="28")),
        (month.in_(("04", "06", "09", "11")), "30"),
        else_="31",
    )
    return or_(
        column.is_(None), func.length(column) != 10, ~column.like("____-__-__"),
        *(~func.substr(column, position, 1).in_(digits) for position in (1, 2, 3, 4, 6, 7, 9, 10)),
        year == "0000", ~month.in_(tuple(f"{n:02}" for n in range(1, 13))),
        day < "01", day > last_day,
    )


def invalid_dated_rows(model, account_filter, date_column, extra_invalid):
    # Posted ledger effects with malformed or impossible business dates cannot
    # safely be attributed to a period. Hold rather than silently include/omit.
    invalid = or_(
        model.amount.is_(None), model.amount < 0,
        invalid_calendar_date(date_column), extra_invalid,
    )
    return (select(func.count()).select_from(model)
            .where(account_filter, _cash_ledger_effect_filter(model), invalid)
            .scalar_subquery())


@router.get("/daily-drawer-summary")
def daily_drawer_summary(response: Response, x_reception_cash_key: str | None = Header(None),
                         db: Session = Depends(get_db)):
    """Current-day ledger movement, NOT cash sales, revenue or all collections."""
    response.headers.update(NO_STORE)
    account_id, account_code = authenticate("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED", x_reception_cash_key)
    return read_drawer_summary(db, account_id, account_code)


def read_drawer_summary(db: Session, account_id: int, account_code: str):
    """Shared validated projection; callers must authenticate and authorize first."""
    day = business_today()
    tx, tr = MoneyTransaction, AccountTransfer
    incoming = and_(tx.financial_account_id == account_id, tx.direction == "in")
    outgoing = and_(tx.financial_account_id == account_id, tx.direction == "out")
    transfer_in = tr.to_account_id == account_id
    transfer_out = tr.from_account_id == account_id

    # Match Accounting's canonical included ledger statuses, including a
    # reversed posted original AND its offsetting posted reversal. Separating
    # transfers avoids pretending that an internal cash move is a sale.
    # One SQL read gives a coherent snapshot under PostgreSQL read committed.
    rows = db.execute(
        select(
            FinancialAccount.opening_balance,
            sum_for(tx, incoming, tx.transaction_date < day),
            sum_for(tx, outgoing, tx.transaction_date < day),
            sum_for(tr, transfer_in, tr.transfer_date < day),
            sum_for(tr, transfer_out, tr.transfer_date < day),
            sum_for(tx, incoming, tx.transaction_date == day),
            sum_for(tx, outgoing, tx.transaction_date == day),
            sum_for(tr, transfer_in, tr.transfer_date == day),
            sum_for(tr, transfer_out, tr.transfer_date == day),
            invalid_dated_rows(tx, tx.financial_account_id == account_id, tx.transaction_date,
                               or_(tx.direction.is_(None), ~tx.direction.in_(["in", "out"]))),
            invalid_dated_rows(tr, or_(transfer_in, transfer_out), tr.transfer_date,
                               tr.from_account_id == tr.to_account_id),
            CashReconciliation,
        )
        .select_from(FinancialAccount)
        .outerjoin(CashReconciliation, and_(
            CashReconciliation.financial_account_id == FinancialAccount.id,
            CashReconciliation.reconciliation_date == day,
        ))
        .where(*scoped_account_conditions(account_id, account_code))
        .limit(2)
    ).all()
    now = datetime.now(timezone.utc)
    if not rows or business_today(now) != day or any(rows[0][9:11]):
        fail()
    base = amount(rows[0][0])
    prior_in, prior_out, prior_tr_in, prior_tr_out, cash_in, cash_out, tr_in, tr_out = (
        amount(value, nonnegative=True) for value in rows[0][1:9]
    )
    opening = base + prior_in - prior_out + prior_tr_in - prior_tr_out
    expected = opening + cash_in - cash_out + tr_in - tr_out

    # A daily ledger projection remains useful even before anyone counts.
    # Never substitute a ledger value for the physical count, and never sum
    # overlapping shift reconciliations for the same date.
    snapshot = {"counted_cash": None, "variance": None, "source_updated_at": None}
    recon = rows[0][11]
    if len(rows) > 1:
        state = "ambiguous"
    elif recon is None:
        state = "missing"
    elif recon.status == "closed":
        try:
            completed, closed_expected = completed_snapshot(recon, day, now)
            if (closed_expected != expected or Decimal(completed["opening_ledger"]) != opening or
                    amount(recon.expected_in) != cash_in + tr_in or
                    amount(recon.expected_out) != cash_out + tr_out):
                fail()
            snapshot = {key: completed[key] for key in snapshot}
            state = "closed"
        except HTTPException:
            state = "unavailable"
    else:
        state = recon.status if recon.status in {
            "open", "counted", "reviewed", "discrepancy_flagged", "reversed"
        } else "unavailable"
    return {
        "business_date": day, "currency": "PHP", "opening_ledger": str(opening),
        "money_in": str(cash_in), "money_out": str(cash_out),
        "transfer_in": str(tr_in), "transfer_out": str(tr_out), "expected_cash": str(expected),
        "reconciliation_status": state, **snapshot, "retrieved_at": now.isoformat(),
    }
