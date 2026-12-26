"""Read only existing, property-scoped Beds24 mirror evidence.

A sync timestamp is neither a source heartbeat nor a complete booking manifest.
No booking, payment, guest, or contact records are exposed or modified.
"""
import hmac
import os
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from app.core.settings import looks_like_placeholder_secret, settings
from app.db.database import get_db
from app.models.entities import Beds24BookingMap, Booking

from app.api.reception_private import require_private_reception_peer

router = APIRouter(dependencies=[Depends(require_private_reception_peer)])


def _configured_scope():
    key = os.getenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", "").strip()
    property_id = os.getenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", "").strip()
    other_keys = {str(value or "").strip() for value in (
        settings.secret_key, settings.integration_receive_secret, settings.integration_secret,
        settings.integration_api_key, settings.integration_password,
        settings.operations_integration_key, settings.accounting_staff_purchase_key,
        os.getenv("ACCOUNTING_RECEPTION_CASH_KEY", "").strip(),
        os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY", ""),
        os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN", ""),
        os.getenv("ACCOUNTING_POS_BREAKFAST_KEY", ""),
    )}
    if (os.getenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_ENABLED") != "true"
            or len(key) < 32 or not key.isascii() or not key.isprintable() or looks_like_placeholder_secret(key)
            or key in other_keys or not re.fullmatch(r"[1-9][0-9]{0,19}", property_id)):
        return None
    return key, property_id


def _validated_timestamp(value: str | None, now: datetime):
    # Accounting's importer sets naive UTC ISO text; old persisted rows may
    # use the equally valid space separator. Do not interpret
    # other formats or future timestamps as evidence that a source is current.
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)?", value
    ):
        return None
    try:
        observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        observed = observed.replace(tzinfo=timezone.utc) if observed.tzinfo is None else observed.astimezone(timezone.utc)
        return observed.isoformat() if observed <= now else None
    except ValueError:
        return None


def _reply(status: int, data: dict):
    return JSONResponse(status_code=status, content=data, headers={"Cache-Control": "private, no-store"})


@router.get("/booking-source-evidence")
def booking_source_evidence(
    x_reception_booking_key: str | None = Header(None),
    db: Session = Depends(get_db),
):
    scope = _configured_scope()
    if scope is None:
        return _reply(503, {"detail": "Reception booking evidence is not configured"})
    key, property_id = scope
    if not x_reception_booking_key or not x_reception_booking_key.isascii() or not hmac.compare_digest(key, x_reception_booking_key):
        return _reply(401, {"detail": "Invalid service credential"})

    # Only the latest currently-successful, still-linked map is evidence of a
    # mirrored booking. An error attempt may overwrite last_synced_at, so do
    # not use a bare MAX over all maps. Unknown property IDs never match.
    successful = (
        db.query(func.max(func.replace(Beds24BookingMap.last_synced_at, " ", "T")))
        .join(Booking, and_(Booking.id == Beds24BookingMap.local_booking_id,
                            Booking.external_source == "beds24",
                            Booking.external_booking_id == Beds24BookingMap.beds24_booking_id))
        .filter(Beds24BookingMap.beds24_property_id == property_id,
                Beds24BookingMap.sync_status == "synced")
        .scalar()
    )
    # Error rows without a confirmed property association cannot be attributed
    # to this property. This is recent known error evidence, not an error census.
    error = (
        db.query(func.max(func.replace(Beds24BookingMap.last_synced_at, " ", "T")))
        .filter(Beds24BookingMap.beds24_property_id == property_id,
                Beds24BookingMap.sync_status == "error")
        .scalar()
    )
    now = datetime.now(timezone.utc)
    return _reply(200, {
        "coverage": "partial_mirror_evidence",
        "complete_manifest_verified": False,
        "source_heartbeat_at": None,
        "latest_linked_successful_mirror_at": _validated_timestamp(successful, now),
        "latest_mapped_error_attempt_at": _validated_timestamp(error, now),
        "retrieved_at": now.isoformat(),
    })
