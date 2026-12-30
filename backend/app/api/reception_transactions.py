"""Named browser-only read view; no generic cashflow permission or transaction writes."""
import os
import re

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.reception_cash import NO_STORE, configured_scope, fail, read_drawer_summary
from app.db.database import get_db
from app.models.entities import User
from app.services import cash_custody, daily_cash_lane as cash, reception_daily_scope as daily
from app.services import reception_payment_observation as payments
from app.services.auth_service import is_integration_username

router = APIRouter()


def allowed_user_ids(raw: str) -> set[int]:
    if not raw or len(raw) > 3000:
        return set()
    entries = raw.split(",")
    if any(not re.fullmatch(r"[1-9][0-9]{0,9}", value) or int(value) > 2147483647 for value in entries):
        return set()
    ids = {int(value) for value in entries}
    return ids if len(ids) == len(entries) else set()


def browser_enabled():
    return os.getenv("ACCOUNTING_RECEPTION_BROWSER_ENABLED") == "true"


def browser_users():
    return allowed_user_ids(os.getenv("ACCOUNTING_RECEPTION_BROWSER_USER_IDS", ""))


def workflow_links_enabled():
    return os.getenv("ACCOUNTING_RECEPTION_WORKFLOW_LINKS_ENABLED") == "true"


def _workflow_links(db, user):
    """Only advertise already authorized workflows for this same Reception Staff ID."""
    try:
        staff_id = daily.staff_actor(db, daily.require_scope(db), user.id)
    except HTTPException:
        return []
    links = []
    for name, load_scope in (("counts", cash_custody.scope), ("cash", cash.config)):
        try:
            scope = load_scope()
            grant = cash.actor(db, scope, user)
            if grant["staff_id"] != staff_id:
                continue
            for account in grant["accounts"]:
                cash.account(db, scope, account)
                if name == "cash":
                    for category in grant["accounts"][account]:
                        cash.category(db, scope, category)
            links.append(name)
        except HTTPException:
            continue
    try:
        if payments.staff_destinations(db, user.id)["required"]:
            links.append("online")
    except HTTPException:
        pass
    return links


@router.get("/daily-drawer-summary")
def reception_transactions_summary(response: Response,
                                   db: Session = Depends(get_db),
                                   user: User = Depends(get_current_user),
                                   x_reception_operator: str | None = Header(None)):
    response.headers.update(NO_STORE)
    if (not browser_enabled() or
            not user.is_active or user.must_change_password or is_integration_username(user.username) or
            user.id not in browser_users()):
        fail(403, "Reception transaction access is not verified for this account")
    if x_reception_operator is not None and x_reception_operator != str(user.id):
        fail(409, "Account changed. Reopen Reception Transactions.")
    # Require the same independently verified account ID/code and validated
    # configuration as the existing source projection, without exposing or
    # accepting the service key in a browser.
    _key, account_id, account_code = configured_scope("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED")
    summary = read_drawer_summary(db, account_id, account_code)
    if x_reception_operator and workflow_links_enabled():
        summary["workflows"] = _workflow_links(db, user)
    return summary
