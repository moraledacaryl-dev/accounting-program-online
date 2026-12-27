"""Named browser-only read view; no generic cashflow permission or transaction writes."""
import os
import re

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.reception_cash import NO_STORE, configured_scope, fail, read_drawer_summary
from app.db.database import get_db
from app.models.entities import User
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


@router.get("/daily-drawer-summary")
def reception_transactions_summary(response: Response,
                                   db: Session = Depends(get_db),
                                   user: User = Depends(get_current_user)):
    response.headers.update(NO_STORE)
    if (os.getenv("ACCOUNTING_RECEPTION_BROWSER_ENABLED") != "true" or
            not user.is_active or user.must_change_password or is_integration_username(user.username) or
            user.id not in allowed_user_ids(os.getenv("ACCOUNTING_RECEPTION_BROWSER_USER_IDS", ""))):
        fail(403, "Reception transaction access is not verified for this account")
    # Require the same independently verified account ID/code and validated
    # configuration as the existing source projection, without exposing or
    # accepting the service key in a browser.
    _key, account_id, account_code = configured_scope("ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED")
    return read_drawer_summary(db, account_id, account_code)
