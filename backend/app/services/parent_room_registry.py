"""Read-only scoped room master labels from protected positive catalog proof."""
from datetime import datetime, timezone
import json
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
        return {
            "coverage": "complete_verified_room_registry" if complete else "verified_mapped_room_subset",
            "property_id": prop, "business_date": now.astimezone(ZoneInfo("Asia/Manila")).date().isoformat(),
            "observed_at": now.isoformat(), "catalog_verified_at": verified_at.isoformat(),
            "physical_room_count": len(active), "room_names": names,
        }
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None
