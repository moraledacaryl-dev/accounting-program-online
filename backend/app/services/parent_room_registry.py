"""Read-only scoped room master labels from protected positive catalog proof."""
from datetime import datetime, timezone
import json
import os
import re
from zoneinfo import ZoneInfo

from app.models.entities import Room, SystemSetting
from app.services.beds24_service import load_beds24_settings
from app.services import reception_room_catalog as catalog


def _label(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and len(value) <= 100 and value.isprintable() else None



def _booked_subset(db, prop, now, verified, evidence, config, names_by_id):
    """Positive scheduled room evidence only; never infer vacant rooms.

    The existing mirror has no complete reservation manifest or block/closure
    census. A known local booking is not proof of arrival or availability.
    """
    from datetime import date, timedelta
    from sqlalchemy import and_
    from app.models.entities import Beds24BookingMap, Booking
    today = now.astimezone(ZoneInfo("Asia/Manila")).date().isoformat()
    rows = (
        db.query(Beds24BookingMap.beds24_check_in, Beds24BookingMap.beds24_check_out,
                 Beds24BookingMap.last_synced_at, Beds24BookingMap.raw_snapshot,
                 Beds24BookingMap.beds24_room_id, Beds24BookingMap.beds24_unit_id,
                 Beds24BookingMap.beds24_booking_id, Booking.status, Booking.room_id)
        .join(Booking, and_(Booking.id == Beds24BookingMap.local_booking_id,
                            Booking.external_source == "beds24",
                            Booking.external_booking_id == Beds24BookingMap.beds24_booking_id))
        .filter(Beds24BookingMap.beds24_property_id == prop,
                Beds24BookingMap.sync_status == "synced",
                Beds24BookingMap.beds24_check_in <= today,
                Beds24BookingMap.beds24_check_out > today)
        .limit(101).all()
    )
    if len(rows) > 100:
        return None
    chosen = set()
    latest = None
    seen = set()
    components = evidence.get("virtual_components")
    for row in rows:
        status, room_id = row.status, row.room_id
        if status not in {"confirmed", "checked_in"}:
            continue
        try:
            if not date.fromisoformat(row.beds24_check_in) <= date.fromisoformat(today) < date.fromisoformat(row.beds24_check_out):
                continue
            stamp = datetime.fromisoformat(row.last_synced_at.replace("Z", "+00:00"))
            stamp = stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp
            if not timedelta() <= now - stamp < timedelta(hours=24):
                continue
            raw = json.loads(row.raw_snapshot or "{}")
            if not isinstance(raw, dict) or type(raw.get("roomQty")) is not int or raw["roomQty"] != 1:
                continue
            # A positive secondary label cannot override an unconfirmed booking.
            if raw.get("status") not in ("confirmed", "new"):
                continue
            if "subStatus" in raw and raw["subStatus"] not in ("none", "walkin", "actionRequired"):
                continue
            if str(raw.get("statusCode") or "").strip().lower() in {
                    "cancelled", "canceled", "noshow", "no_show", "blocked", "blackout",
                    "out_of_service", "outofservice", "black", "cancelledbyguest", "cancelledbyhost",
                    "allotment", "waitlist", "nonpayment", "checkedout", "checked_out", "departed",
                    "completed", "request", "inquiry"}:
                continue
            rid, uid = catalog._id(row.beds24_room_id), catalog._id(row.beds24_unit_id)
            ref = catalog._id(row.beds24_booking_id)
            if not ref or ref in seen:
                continue
            if any(catalog._id(raw[k]) != ref for k in ("id", "bookId") if raw.get(k) not in (None, "")):
                continue
            # Older snapshots can omit fields. Reject any explicit contradiction.
            if any(k in raw and catalog._id(raw[k]) != expected for k, expected in (
                    ("propertyId", prop), ("roomId", rid), ("unitId", uid))):
                continue
            if any(k in raw and raw[k] != expected for k, expected in (
                    ("arrival", row.beds24_check_in), ("departure", row.beds24_check_out))):
                continue
            entry = verified.get(rid)
            if (not entry or uid != entry["unit_id"] or room_id != entry["local_room_id"]
                    or config.get("room_map_by_room_id", {}).get(rid) != room_id
                    or config.get("room_map_by_unit_id", {}).get(uid, room_id) != room_id):
                continue
            if entry["kind"] == "physical":
                ids = {room_id}
            else:
                # Only protected, explicitly classified dependency graph.
                source_ids = components.get(rid) if isinstance(components, dict) else None
                if (not isinstance(source_ids, list) or len(source_ids) < 2
                        or not all(isinstance(x, str) for x in source_ids)
                        or len(set(source_ids)) != len(source_ids)
                        or not all(x in verified and verified[x]["kind"] == "physical" for x in source_ids)):
                    continue
                ids = {verified[x]["local_room_id"] for x in source_ids}
            if not ids or not ids <= names_by_id.keys():
                continue
            chosen.update(ids)
            seen.add(ref)
            latest = stamp if latest is None else min(latest, stamp)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue
    if not chosen or latest is None:
        return None
    labels = [names_by_id[i] for i in chosen]
    return {"coverage": "reported_booked_physical_subset",
            "count": len(chosen), "names": sorted(labels, key=str.casefold) if all(labels) and
            len({label.casefold() for label in labels}) == len(labels) else None,
            "oldest_mirrored_at": latest.isoformat()}

def read_parent_registry(db, prop, *, now=None, service_key=None):
    now = now or datetime.now(timezone.utc)
    if not catalog.enabled():
        return None
    config = load_beds24_settings(db)
    if config.get("enabled") is not True:
        return None
    if service_key and service_key in (config.get("access_token"), config.get("refresh_token")):
        return None  # never authorize the registry with an existing provider credential
    row = db.query(SystemSetting.value_json).filter(SystemSetting.key == catalog.CACHE_KEY).one_or_none()
    if row is None:
        return None
    # Parse the SAME cache bytes so timestamp, map validation, classification,
    # completeness and room labels cannot be combined across two revisions.
    verified = catalog._parse_cache(row.value_json, prop, config, now)
    if not verified:
        return None
    try:
        evidence = json.loads(row.value_json)
        verified_at = datetime.fromisoformat(evidence["verified_at"])
        physical_ids = {entry["local_room_id"] for entry in verified.values() if entry["kind"] == "physical"}
        if not physical_ids:
            return None
        # Room master only. Never query Booking, folio, guest, status/occupancy,
        # notes, rates or identity references; never call the provider.
        active = db.query(Room.id, Room.name).filter(Room.id.in_(physical_ids),
                                                     Room.is_active.is_(True)).all()
        if not active:
            return None
        labels = [_label(room.name) for room in active]
        names = sorted(labels, key=str.casefold) if (
            all(labels) and len({label.casefold() for label in labels}) == len(labels)) else None
        products = evidence.get("source_product_count")
        graph = evidence.get("catalog_fingerprint")
        # Old protected cache proves the mapped singleton subset, not the
        # total registry. Complete requires exact observed product cardinality
        # and a validated graph from a fresh protected capture/refresh.
        complete = (type(products) is int and 0 < products <= catalog.MAX_PRODUCTS
                    and products == len(verified) and isinstance(graph, str)
                    and re.fullmatch(r"[a-f0-9]{64}", graph) is not None
                    and len(active) == len(physical_ids))
        result = {
            "coverage": "complete_verified_room_registry" if complete else "verified_mapped_room_subset",
            "property_id": prop, "business_date": now.astimezone(ZoneInfo("Asia/Manila")).date().isoformat(),
            "observed_at": now.isoformat(), "catalog_verified_at": verified_at.isoformat(),
            "physical_room_count": len(active), "room_names": names,
        }
        from app.services import parent_booked_room_proof as booked_proof
        if booked_proof.enabled():
            result["booked_rooms"] = booked_proof.read_cached(db, prop, now, verified, evidence,
                {room.id: _label(room.name) for room in active}, complete=complete and names is not None)
        elif os.getenv("ACCOUNTING_PARENT_BOOKED_ROOM_SUBSET_ENABLED") == "true":
            result["booked_rooms"] = _booked_subset(db, prop, now, verified, evidence, config,
                                                     {room.id: _label(room.name) for room in active})
        return result
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None
