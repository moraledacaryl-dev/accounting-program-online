"""Default-off, service-key-only candidate for a live scheduled booking count."""
import hmac
import os
import re

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse

from app.core.settings import looks_like_placeholder_secret, settings
from app.services.reception_beds24_schedule import ScheduleUnavailable, read_schedule_counts

from app.api.reception_private import require_private_reception_peer

router = APIRouter(dependencies=[Depends(require_private_reception_peer)])


def _configured_scope():
    key = os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY", "").strip()
    token = os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN", "").strip()
    property_id = os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_ID", "").strip()
    other_keys = {str(value or "").strip() for value in (
        settings.secret_key, settings.integration_receive_secret,
        settings.integration_secret, settings.integration_api_key, settings.integration_password,
        settings.operations_integration_key, settings.accounting_staff_purchase_key,
        os.getenv("ACCOUNTING_RECEPTION_CASH_KEY", ""),
        os.getenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", ""),
        os.getenv("ACCOUNTING_POS_BREAKFAST_KEY", ""),
        os.getenv("ACCOUNTING_PARENT_POOL_PAYMENTS_KEY", ""),
    )}
    # The official filter's day is the provider property's timezone. The V2
    # property response does not expose timezone; require an owner-verified
    # setting before attempting any live read, never assume the OS time.
    if (os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_ENABLED") != "true"
            or os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE") != "Asia/Manila"
            or os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE_VERIFIED") != "true"
            or len(key) < 32 or not re.fullmatch(r"[!-~]+", key) or looks_like_placeholder_secret(key)
            or len(token) < 16 or not re.fullmatch(r"[!-~]+", token) or looks_like_placeholder_secret(token)
            or key in other_keys or token in other_keys or hmac.compare_digest(key, token)
            or not re.fullmatch(r"[1-9][0-9]{0,18}", property_id) or int(property_id) > 2**63-1):
        return None
    return key, token, int(property_id)


def _reply(status, payload):
    return JSONResponse(status_code=status, content=payload, headers={"Cache-Control": "private, no-store"})


@router.get("/booking-schedule")
def booking_schedule(x_reception_schedule_key: str | None = Header(None)):
    scope = _configured_scope()
    if scope is None:
        return _reply(503, {"detail": "Reception booking schedule is not configured"})
    key, token, property_id = scope
    if not x_reception_schedule_key or not x_reception_schedule_key.isascii() or not hmac.compare_digest(key, x_reception_schedule_key):
        return _reply(401, {"detail": "Invalid service credential"})
    try:
        return _reply(200, read_schedule_counts(token, property_id))
    except ScheduleUnavailable:
        return _reply(503, {"detail": "Reception booking schedule is unavailable"})
