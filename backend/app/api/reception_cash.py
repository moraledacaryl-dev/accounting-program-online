"""Minimal, default-off cash reconciliation view for Reception."""
import hmac
import math
import os
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.orm import Session

from app.core.business_clock import business_today
from app.core.settings import looks_like_placeholder_secret, settings
from app.db.database import get_db
from app.models.entities import CashReconciliation, FinancialAccount

router = APIRouter()


def configured_scope():
    key = os.getenv("ACCOUNTING_RECEPTION_CASH_KEY", "").strip()
    account_id = os.getenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID", "").strip()
    existing = {settings.integration_receive_secret, settings.secret_key,
                getattr(settings, "accounting_staff_purchase_key", None),
                os.getenv("ACCOUNTING_POS_BREAKFAST_KEY", "")}
    if (os.getenv("ACCOUNTING_RECEPTION_CASH_ENABLED") != "true" or
            len(key) < 32 or not key.isascii() or looks_like_placeholder_secret(key) or
            key in existing or not account_id.isdecimal() or int(account_id) < 1):
        raise HTTPException(503, "Reception cash view is not configured")
    return key, int(account_id)


@router.get("/daily-cash")
def daily_cash(response: Response, x_reception_cash_key: str | None = Header(None), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    key, account_id = configured_scope()
    if not x_reception_cash_key or not x_reception_cash_key.isascii() or not hmac.compare_digest(key, x_reception_cash_key):
        raise HTTPException(401, "Invalid service credential")
    account = db.query(FinancialAccount).filter(FinancialAccount.id == account_id).first()
    if not account or not account.is_active or account.account_type != "cash_drawer":
        raise HTTPException(503, "Reception cash view is unavailable")
    day = business_today()
    rows = (db.query(CashReconciliation)
            .filter(CashReconciliation.financial_account_id == account_id,
                    CashReconciliation.reconciliation_date == day)
            .limit(2).all())
    if len(rows) != 1 or rows[0].status != "closed":
        raise HTTPException(503, "Reception cash view is unavailable")
    row = rows[0]
    values = (row.opening_balance, row.actual_counted, row.variance)
    if not all(isinstance(v, (int, float, Decimal)) and math.isfinite(v) for v in values):
        raise HTTPException(503, "Reception cash view is unavailable")
    return {"business_date": day, "currency": account.currency,
            "opening_ledger": str(values[0]), "counted_cash": str(values[1]), "variance": str(values[2]),
            "source_updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "retrieved_at": datetime.now(timezone.utc).isoformat()}
