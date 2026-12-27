"""Read only existing, property-scoped Beds24 mirror evidence.

A sync timestamp is neither a source heartbeat nor a complete booking manifest.
No booking, payment, guest, or contact records are exposed or modified.
"""
import hmac
import json
import math
import os
import re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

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


@router.get("/booking-mirror-list")
def booking_mirror_list(
    x_reception_booking_key: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Today's known linked mirrored records; never a complete occupancy roster."""
    scope = _configured_scope()
    if scope is None or os.getenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED") != "true":
        return _reply(503, {"detail": "Reception booking list is not configured"})
    key, property_id = scope
    if not x_reception_booking_key or not x_reception_booking_key.isascii() or not hmac.compare_digest(key, x_reception_booking_key):
        return _reply(401, {"detail": "Invalid service credential"})

    now = datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo("Asia/Manila")).date()
    today = day.isoformat()
    # Both source dates are required: don't infer from stale/fallback local booking dates.
    records = (
        db.query(Beds24BookingMap, Booking)
        .join(Booking, and_(Booking.id == Beds24BookingMap.local_booking_id,
                            Booking.external_source == "beds24",
                            Booking.external_booking_id == Beds24BookingMap.beds24_booking_id))
        .filter(Beds24BookingMap.beds24_property_id == property_id,
                Beds24BookingMap.sync_status == "synced",
                Beds24BookingMap.beds24_check_in <= today,
                Beds24BookingMap.beds24_check_out >= today)
        .order_by(Beds24BookingMap.beds24_check_in, Beds24BookingMap.id)
        .limit(101).all()
    )
    if len(records) > 100:
        return _reply(503, {"detail": "Reception booking list exceeds safe read limit"})
    rows = []
    for mapping, booking in records:
        timestamp = _validated_timestamp(mapping.last_synced_at, now)
        try:
            check_in = date.fromisoformat(mapping.beds24_check_in)
            check_out = date.fromisoformat(mapping.beds24_check_out)
            raw = json.loads(mapping.raw_snapshot or "{}")
            if not isinstance(raw, dict) or check_in > day or check_out < day or check_in >= check_out:
                continue
        except (ValueError, TypeError):
            continue
        if timestamp is None or booking.status in {"cancelled", "no_show"}:
            continue
        statuses = [str(raw.get(name) or "").strip().lower() for name in ("subStatus", "status", "statusCode")]
        if any(status in {"cancelled", "canceled", "noshow", "no_show"} for status in statuses):
            continue
        if not any(status in {"new", "reserved", "confirmed", "booked", "arrived", "checkedin", "checked_in", "inhouse", "in_house",
                              "staying", "checkedout", "checked_out", "departed", "completed"} for status in statuses):
            continue
        def label(value, max_chars=100):
            if not isinstance(value, str) or not value.strip():
                return None
            value = value.strip()
            return value if len(value) <= max_chars and value.isprintable() else None

        # Source unit is the actual assignment; roomName may be a room type.
        guest = label(booking.guest_name, 255)
        if guest and re.sub(r"[\W_]+", "", guest.casefold()) in {"unnamedguest", "unknownguest", "guest", "unknown", "noguest", "na", "none", "tba", "pending"}:
            guest = None
        adults, children = mapping.beds24_num_adult, mapping.beds24_num_child
        count = adults + children if all(type(n) is int and 0 <= n <= 100 for n in (adults, children)) else None
        # Only an explicit, valid source balance *with currency* can be shown.
        balance = None
        incoming = raw.get("totalBalance")
        if raw.get("currency") == "PHP" and incoming is not None and not isinstance(incoming, bool):
            try:
                number = float(incoming)
                if math.isfinite(number) and abs(number) <= 1_000_000 and number == mapping.beds24_total_balance:
                    balance = f"{number:.2f}"
            except (TypeError, ValueError, OverflowError):
                pass
        rows.append({"guest_name": guest, "room_name": label(mapping.beds24_room_name),
                     "unit_name": label(mapping.beds24_unit_name), "arrival": check_in.isoformat(),
                     "departure": check_out.isoformat(), "guest_count": count,
                     "schedule": "arrival" if check_in == day else "checkout" if check_out == day else "overnight",
                     "mirrored_at": timestamp, "mirrored_balance_php": balance})
    return _reply(200, {"coverage": "partial_booking_mirror", "complete_manifest_verified": False,
                       "property_id": property_id, "business_date": today, "retrieved_at": now.isoformat(), "rows": rows})
