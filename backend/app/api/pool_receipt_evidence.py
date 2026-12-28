"""Private GET only. Intentionally unmounted until Accounting has closed-day proof."""
import hmac
import json
import os
import unicodedata
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse

from app.api.reception_private import require_private_reception_peer
from app.services.pool_receipt_evidence import require, snapshot


def _authorized_key():
    from app.core.settings import settings, looks_like_placeholder_secret as placeholder

    key = os.getenv("ACCOUNTING_POOL_RECEIPTS_KEY", "").strip()
    other = [settings.secret_key, settings.integration_receive_secret, settings.integration_secret,
             settings.integration_api_key, settings.integration_password, settings.operations_integration_key,
             settings.accounting_staff_purchase_key]
    other.extend(os.getenv(name, "") for name in (
        "ACCOUNTING_RECEPTION_CASH_KEY", "ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY",
        "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY", "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN",
        "ACCOUNTING_POS_BREAKFAST_KEY"))
    require(32 <= len(key) <= 256 and key.isascii() and key.isprintable() and not placeholder(key))
    require(key not in {str(value or "").strip() for value in other})
    return key


def _verify_review(row, approval, review, fetched_at):
    require(review and type(review["reviewer_id"]) is int and review["reviewer_id"] == approval.owner_id)
    require(review["reviewer"] == row.approved_by)
    captured = datetime.fromisoformat(row.transaction_at)
    reviewed = datetime.fromisoformat(review["reviewed_at"])
    require(captured.utcoffset() is not None and reviewed.utcoffset() is not None)
    require(captured <= reviewed <= fetched_at)


def _rows(db, day, proof):
    from sqlalchemy import and_, or_, select
    from app.models.entities import MoneyTransaction as Tx, User
    from app.services import daily_cash_lane as lane

    scope = lane.config()
    box = lane.account(db, scope, "pool_money")
    category = lane.category(db, scope, "pool_sales")
    require((box.id, box.code, category["id"]) == (proof.account_id, proof.account_code, proof.taxonomy_id))
    require(box.account_type in {"cash_drawer", "petty_cash"})
    for label in (box.code, box.name):
        plain = "".join(c for c in unicodedata.normalize("NFKD", label.casefold()) if c.isalnum())
        require("poolcafe" not in plain and "cafepool" not in plain)
    mapping = tuple(category[key] for key in ("module", "category", "bucket", "item"))
    same_category = and_(*(col == val for col, val in zip(
        (Tx.module, Tx.category, Tx.subcategory, Tx.level3_item), mapping)))
    # Do not filter out unresolved rows in SQL or truncate to a partial total.
    stmt = select(Tx).where(Tx.transaction_date == day.isoformat(),
                            or_(Tx.financial_account_id == box.id, same_category)).order_by(Tx.id).limit(1001)
    rows = db.execute(stmt).scalars().all()
    require(len(rows) <= 1000)
    approvals = {item.transaction_id: item for item in proof.approvals}
    for row in rows:
        require((row.module, row.category, row.subcategory, row.level3_item) == mapping)
        require(not any((row.linked_record_type, row.linked_record_id, row.receivable_id, row.payable_id)))
        require(not lane.duplicate(db, row.reference_no, exclude=row.id))
        if row.status == "approved":
            a = approvals[row.id]
            review = lane.prior_review(row)
            _verify_review(row, a, review, proof.fetched_at)
            audit = json.dumps(review, sort_keys=True, separators=(",", ":"))
            require(row.notes.splitlines()[1:] == ["Approved: Daily cash review " + audit])
            recorder, owner = db.get(User, a.recorder_id), db.get(User, a.owner_id)
            require(recorder and owner and (row.created_by, row.approved_by) == (recorder.username, owner.username))
            grant = lane.actor(db, scope, recorder)
            lane.reviewer(scope, owner)
            require(grant["staff_id"] == a.staff_id and "pool_sales" in grant["accounts"].get("pool_money", []))
        marker = lane.row_meta(row)
        # Only the exact structured prefix emitted by #463 is valid. Never
        # parse the employee's free text or the appended approval reason.
        require(row.notes.splitlines()[0] == json.dumps(marker, sort_keys=True, separators=(",", ":")))
        yield row, marker


def private_router(get_db, read_closed_day):
    """Both dependencies must come from Accounting. No client-supplied proof or grants."""
    router = APIRouter(dependencies=[Depends(require_private_reception_peer)])

    @router.get("/pool-receipts/{business_date}", include_in_schema=False)
    def read(business_date: date, db=Depends(get_db), x_pool_receipts_key: str | None = Header(None)):
        headers = {"Cache-Control": "private, no-store"}
        def unavailable(status):
            return JSONResponse({"detail": "Payments unavailable"}, status_code=status, headers=headers)
        if os.getenv("ACCOUNTING_POOL_RECEIPTS_ENABLED") != "true":
            return unavailable(404)
        try:
            key = _authorized_key()
            if not x_pool_receipts_key or not x_pool_receipts_key.isascii() or not hmac.compare_digest(key, x_pool_receipts_key):
                return unavailable(401)
            with db.no_autoflush:
                proof = read_closed_day(db, business_date)
                require(proof is not None)
                rows = _rows(db, business_date, proof)
                payload = snapshot(business_date, proof, rows, datetime.now(timezone.utc))
            return JSONResponse(payload, headers=headers)
        except (HTTPException, ValueError, TypeError, AttributeError, KeyError, ArithmeticError):
            return unavailable(503)

    return router
