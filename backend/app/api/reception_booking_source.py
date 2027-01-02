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
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, selectinload

from app.core.settings import looks_like_placeholder_secret, settings
from app.db.database import get_db
from app.models.entities import Beds24BookingMap, Booking, BookingFolio
from app.services.beds24_service import load_beds24_settings
from app.services.reception_room_catalog import cached_room_catalog
from app.services.parent_room_registry import read_parent_registry
from app.services.guest_service import folio_balance_summary, POSITIVE_FOLIO_TYPES, NEGATIVE_FOLIO_TYPES
from app.services.system_settings_service import load_system_settings
from app.services.reception_room_state_coverage import room_state_coverage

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
        os.getenv("ACCOUNTING_PARENT_POOL_PAYMENTS_KEY", ""),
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


def _label(value, max_chars=100):
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    return value if len(value) <= max_chars and value.isprintable() else None


def _source_id(value):
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    return value if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value) else None


def _room_labels(mapping, booking, settings, room_units, unit_rooms, room_props, catalog=None, source_room_qty=None, virtual_holds=()):
    """Return only source labels, or labels of a proven explicit active local link.

    Unit IDs may be reused across room types/properties, while a room ID may
    represent multiple units. A room-ID agreement alone never proves an
    assigned physical unit. Do not use Booking.room_name or auto-link guesses.
    """
    rid = _source_id(mapping.beds24_room_id)
    uid = _source_id(mapping.beds24_unit_id)
    source_room = _label(mapping.beds24_room_name)
    source_unit = _label(mapping.beds24_unit_name)
    room_target = settings["room_map_by_room_id"].get(rid)
    unit_target = settings["room_map_by_unit_id"].get(uid)
    unresolved = source_room or (f"Beds24 room/type ID {rid}" if rid else
                                f"Beds24 unit ID {uid}" if uid else None)
    certified = (catalog or {}).get(rid)
    if certified is not None:
        room = booking.room
        if (type(source_room_qty) is not int or source_room_qty != 1 or
                uid != certified["unit_id"] or room_props.get(rid) != {mapping.beds24_property_id} or
                room is None or not room.is_active or
                booking.room_id != room.id or room_target != room.id or
                certified["local_room_id"] != room.id or
                (unit_target is not None and unit_target != room.id)):
            return unresolved, None
        local_label = _label(room.name) or _label(room.room_no)
        if certified["kind"] == "virtual":
            return local_label or unresolved, None
        room_type = room.room_type
        type_name = _label(room_type.name) if room_type is not None and room_type.is_active else None
        return type_name or source_room or local_label, local_label
    # An expired or map-drifted certificate never proves a physical unit.
    # If the last reviewed property-scoped product was virtual, suppress the
    # legacy physical label until it has fresh evidence, without claiming a
    # local mapping from stale data. Flag-off still preserves legacy behavior.
    if rid in virtual_holds:
        return unresolved, None
    if room_target is None and unit_target is None:
        return unresolved, source_unit
    targets = {target for target in (room_target, unit_target) if target is not None}
    room = booking.room
    if (len(targets) != 1 or room is None or not room.is_active
            or booking.room_id != room.id or targets != {room.id}):
        return unresolved, None
    # A unit map can prove a physical local assignment only if this source
    # identifier has not appeared under another property/room pair.
    unique_unit = uid is not None and unit_rooms.get(uid) == {(mapping.beds24_property_id, rid)}
    if unit_target == room.id and unique_unit:
        room_type = room.room_type
        type_name = _label(room_type.name) if room_type is not None and room_type.is_active else None
        return type_name or source_room, _label(room.name) or _label(room.room_no)
    if (room_target == room.id and room_props.get(rid) == {mapping.beds24_property_id}
            and len(room_units.get(rid, set())) <= 1 and unit_target is None):
        # A local room link is useful context; with no proven unit the UI
        # explicitly marks the assignment as unconfirmed.
        return _label(room.name) or _label(room.room_no) or unresolved, None
    return unresolved, None


def _accounting_folio_details(booking, raw, currency):
    """Reuse the local Accounting folio ledger, not the raw Beds24 total.

    Exactly one linked folio with finite real lines is required. Accounting's
    dashboard selects the latest folio and defaults missing balances to zero;
    this private projection deliberately refuses ambiguity and missing data.
    """
    result = {
        "accounting_booking_ref": f"BOOK-{booking.id}",
        "accounting_status": booking.status if booking.status in {"confirmed", "checked_in", "checked_out"} else None,
        "accounting_folio_balance_php": None,
    }
    if currency != "PHP" or raw.get("currency") not in (None, "", "PHP"):
        return result
    folios = list(booking.folios or [])
    if len(folios) != 1 or folios[0].booking_id != booking.id or not folios[0].lines:
        return result
    try:
        # The internal legacy ledger intentionally treats unrecognized line
        # types as charges. That fallback cannot establish a remotely usable
        # payment balance: it can turn an unknown credit/adjustment into a
        # fabricated zero due. Require an explicit known type for every line.
        known_types = POSITIVE_FOLIO_TYPES | NEGATIVE_FOLIO_TYPES
        if any(not isinstance(line.line_type, str) or line.line_type.strip().lower() not in known_types
               or line.amount is None or not math.isfinite(float(line.amount)) for line in folios[0].lines):
            return result
        balance = folio_balance_summary(folios[0]).get("balance")
        if not isinstance(balance, bool) and balance is not None and math.isfinite(balance) and abs(balance) <= 1_000_000:
            result["accounting_folio_balance_php"] = f"{round(balance, 2):.2f}"
    except (ValueError, TypeError, OverflowError):
        pass
    return result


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
    # Folio projection is a separately approved default-off enhancement.
    include_folio_details = os.getenv("ACCOUNTING_RECEPTION_FOLIO_DETAILS_ENABLED") == "true"
    currency = load_system_settings(db).get("general", {}).get("currency") if include_folio_details else None
    query = db.query(Beds24BookingMap, Booking)
    if include_folio_details:
        query = query.options(selectinload(Booking.folios).selectinload(BookingFolio.lines))
    records = (
        query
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
    # Query only relevant source identifiers, never guest details. A unit map
    # is global, so detect repeated unit IDs across properties as well as rooms.
    room_ids = {_source_id(mapping.beds24_room_id) for mapping, _ in records} - {None}
    unit_ids = {_source_id(mapping.beds24_unit_id) for mapping, _ in records} - {None}
    room_units, unit_rooms, room_props = {}, {}, {}
    if room_ids or unit_ids:
        associations = db.query(Beds24BookingMap.beds24_property_id, Beds24BookingMap.beds24_room_id,
                                Beds24BookingMap.beds24_unit_id).filter(
            or_(Beds24BookingMap.beds24_room_id.in_(room_ids),
                Beds24BookingMap.beds24_unit_id.in_(unit_ids))
        ).distinct().all()
        for prop, raw_room, raw_unit in associations:
            rid, uid = _source_id(raw_room), _source_id(raw_unit)
            if rid:
                room_props.setdefault(rid, set()).add(prop)
            if rid and uid:
                room_units.setdefault(rid, set()).add((prop, uid))
            if uid:
                unit_rooms.setdefault(uid, set()).add((prop, rid))
    mapping_settings = load_beds24_settings(db)
    catalog, virtual_holds = cached_room_catalog(db, property_id, mapping_settings, now, include_virtual_holds=True)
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
        room_name, unit_name = _room_labels(mapping, booking, mapping_settings, room_units, unit_rooms, room_props, catalog, raw.get("roomQty"), virtual_holds)
        guest = _label(booking.guest_name, 255)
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
        row = {"guest_name": guest, "room_name": room_name,
                     "unit_name": unit_name, "arrival": check_in.isoformat(),
                     "departure": check_out.isoformat(), "guest_count": count,
                     "schedule": "arrival" if check_in == day else "checkout" if check_out == day else "overnight",
                     "mirrored_at": timestamp, "mirrored_balance_php": balance}
        if include_folio_details:
            row.update(_accounting_folio_details(booking, raw, currency))
            # Exact property-scoped linked provider ID, never a guest/payment URL,
            # session token, OTA reference or the local BOOK- id. The receiver
            # validates the numeric ID again and builds the verified host link.
            linked_id = _source_id(mapping.beds24_booking_id)
            source_ids = [_source_id(raw[k]) for k in ('id', 'bookId') if k in raw and raw[k] not in (None, '')]
            row['beds24_booking_id'] = (linked_id if linked_id and linked_id == booking.external_booking_id
                                        and all(source_id == linked_id for source_id in source_ids) else None)
        rows.append(row)
    return _reply(200, {"coverage": "partial_booking_mirror", "complete_manifest_verified": False,
                       "property_id": property_id, "business_date": today, "retrieved_at": now.isoformat(), "rows": rows,
                       "room_state_coverage": room_state_coverage(db, property_id=property_id, now=now,
                                                                    records=records, config=mapping_settings)})


def _parent_registry_scope():
    key = os.getenv("ACCOUNTING_PARENT_ROOM_REGISTRY_KEY", "").strip()
    prop = os.getenv("ACCOUNTING_PARENT_ROOM_REGISTRY_PROPERTY_ID", "").strip()
    other_keys = {str(value or "").strip() for value in (
        settings.secret_key, settings.integration_receive_secret, settings.integration_secret,
        settings.integration_api_key, settings.integration_password, settings.operations_integration_key,
        settings.accounting_staff_purchase_key,
        os.getenv("ACCOUNTING_RECEPTION_CASH_KEY", ""),
        os.getenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", ""),
        os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY", ""),
        os.getenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN", ""),
        os.getenv("ACCOUNTING_POS_BREAKFAST_KEY", ""),
        os.getenv("ACCOUNTING_PARENT_POOL_PAYMENTS_KEY", ""),
        os.getenv("ACCOUNTING_POOL_RECEIPT_EVIDENCE_KEY", ""),
        os.getenv("ACCOUNTING_POOL_RECEIPTS_KEY", ""),
        os.getenv("ACCOUNTING_POOL_REGISTER_KEY", ""),
        os.getenv("RECEPTION_ACCOUNTING_POOL_RECEIPTS_KEY", ""),
    )}
    if (os.getenv("ACCOUNTING_PARENT_ROOM_REGISTRY_ENABLED") != "true"
            or os.getenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED") != "true"
            or prop != os.getenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", "").strip()
            or not re.fullmatch(r"[1-9][0-9]{0,19}", prop)
            or len(key) < 32 or len(set(key)) < 12 or not re.fullmatch(r"[!-~]+", key)
            or looks_like_placeholder_secret(key) or key in other_keys):
        return None
    return key, prop


@router.get("/parent-room-registry")
def parent_room_registry(x_parent_room_registry_key: str | None = Header(None), db: Session = Depends(get_db)):
    """Separate private same-host service grant. No browser/user or booking access."""
    scope = _parent_registry_scope()
    if scope is None:
        return _reply(503, {"detail": "Parent room registry is not configured"})
    key, prop = scope
    if not x_parent_room_registry_key or not x_parent_room_registry_key.isascii() or not hmac.compare_digest(key, x_parent_room_registry_key):
        return _reply(401, {"detail": "Invalid service credential"})
    data = read_parent_registry(db, prop, service_key=key)
    return _reply(200, data) if data else _reply(503, {"detail": "Verified room registry is unavailable"})
