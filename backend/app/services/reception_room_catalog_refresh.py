"""Restricted recurring refresh of an already owner-reviewed room catalog.

An operator creates an immutable plan from current verified proof. The worker
may only extend that exact evidence; it cannot approve new classifications or
mappings. Logs/statuses contain no provider IDs, credentials or response bodies.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re

from app.models.entities import Room, SystemSetting
from app.services.beds24_service import load_beds24_settings
from app.services import reception_room_catalog as catalog

PLAN_VERSION = 1
DUE = timedelta(hours=18)
HEX = re.compile(r"[a-f0-9]{64}\Z")


class RefreshUnavailable(ValueError):
    pass


def _now():
    return datetime.now(timezone.utc)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _load_raw(value):
    try:
        data = json.loads(value or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _stamp(data):
    try:
        value = datetime.fromisoformat(data["verified_at"])
        return value if value.tzinfo is not None else None
    except (KeyError, TypeError, ValueError):
        return None


def _counts(rooms):
    return (sum(e["kind"] == "physical" for e in rooms.values()), sum(e["kind"] == "virtual" for e in rooms.values()))


def validate_plan(plan):
    expected = {"version", "approved_at", "property_id", "virtual_rooms", "dependency_physical_rooms",
                "expected_physical", "expected_virtual", "map_fingerprint", "catalog_fingerprint", "projection_fingerprint"}
    if not isinstance(plan, dict) or set(plan) != expected or type(plan["version"]) is not int or plan["version"] != PLAN_VERSION:
        raise RefreshUnavailable("Invalid approved room catalog plan")
    if not catalog._id(plan["property_id"]):
        raise RefreshUnavailable("Invalid approved property")
    for key in ("map_fingerprint", "catalog_fingerprint", "projection_fingerprint"):
        if not isinstance(plan[key], str) or not HEX.fullmatch(plan[key]):
            raise RefreshUnavailable("Invalid approved catalog fingerprint")
    for key in ("virtual_rooms", "dependency_physical_rooms"):
        values = plan[key]
        if (not isinstance(values, list) or len(values) > catalog.MAX_PRODUCTS or
                not all(isinstance(v,str) and catalog._id(v) for v in values) or len(set(values)) != len(values)):
            raise RefreshUnavailable("Invalid approved dependency classification")
    if set(plan["virtual_rooms"]) & set(plan["dependency_physical_rooms"]):
        raise RefreshUnavailable("Overlapping approved classifications")
    physical, virtual = plan["expected_physical"], plan["expected_virtual"]
    if (type(physical) is not int or type(virtual) is not int or physical < 0 or virtual < 0 or
            not 0 < physical + virtual <= catalog.MAX_PRODUCTS or virtual != len(plan["virtual_rooms"]) or
            physical < len(plan["dependency_physical_rooms"])):
        raise RefreshUnavailable("Invalid approved room counts")
    try:
        stamp = datetime.fromisoformat(plan["approved_at"])
        if stamp.tzinfo is None or stamp > _now():
            raise ValueError
    except (TypeError, ValueError):
        raise RefreshUnavailable("Invalid approved timestamp") from None
    return plan


def _row(db, *, lock=False):
    query = db.query(SystemSetting).filter_by(key=catalog.CACHE_KEY).populate_existing()
    return (query.with_for_update() if lock else query).one_or_none()


def prepare_plan(db, *, expected_property, virtual_rooms=(), dependency_physical_rooms=(),
                 expected_physical, expected_virtual):
    """Protected root approval preparation, no database write."""
    config = load_beds24_settings(db)
    row = _row(db)
    old_raw = row.value_json if row else None
    existing = catalog._parse_cache(old_raw, expected_property, config, _now())
    if not existing or _counts(existing) != (expected_physical, expected_virtual):
        raise RefreshUnavailable("Current verified cache does not match the reviewed counts")
    proof = catalog.read_proof(db, expected_property=expected_property, virtual_rooms=virtual_rooms,
                               dependency_physical_rooms=dependency_physical_rooms)
    previous_fingerprint = _load_raw(old_raw).get("catalog_fingerprint")
    if (proof["rooms"] != existing or not proof.get("catalog_fingerprint") or
            previous_fingerprint not in (None, proof["catalog_fingerprint"])):
        raise RefreshUnavailable("Official catalog differs from current reviewed proof")
    current = _row(db)
    if current is None or current.value_json != old_raw:
        raise RefreshUnavailable("Reviewed cache changed during approval preparation")
    plan = {"version": PLAN_VERSION, "approved_at": _now().isoformat(), "property_id": expected_property,
            "virtual_rooms": sorted(virtual_rooms), "dependency_physical_rooms": sorted(dependency_physical_rooms),
            "expected_physical": expected_physical, "expected_virtual": expected_virtual,
            "map_fingerprint": proof["map_fingerprint"], "catalog_fingerprint": proof["catalog_fingerprint"],
            "projection_fingerprint": _digest(proof["rooms"])}
    return validate_plan(plan)


def _matches(data, plan):
    """Legacy v1 cache may not yet carry the new catalog graph digest."""
    try:
        return (data.get("property_id") == plan["property_id"] and
                data.get("map_fingerprint") == plan["map_fingerprint"] and
                data.get("catalog_fingerprint") in (None, plan["catalog_fingerprint"]) and
                _digest(data.get("rooms")) == plan["projection_fingerprint"])
    except (TypeError, ValueError):
        return False


def _hold(db, old_raw, plan):
    # Only invalidate the exact previously approved cache we observed. A newer
    # operator certificate must not be overwritten by an old periodic approval.
    row = _row(db, lock=True)
    if row is None or row.value_json != old_raw or not _matches(_load_raw(row.value_json), plan):
        db.rollback()
        return "hold_review"
    value = _load_raw(row.value_json)
    # Record the actual later confirmation under the row lock, never the
    # earlier worker start time or caller-supplied due-check timestamp.
    value["invalidated_at"] = _now().isoformat()
    row.value_json = json.dumps(value, sort_keys=True, separators=(",", ":"))
    row.updated_by = "protected-room-catalog-refresh-hold"
    db.commit()
    return "hold_review"


def refresh_due(db, plan, *, now=None):
    """Return a sanitized outcome; only the matching private evidence can change."""
    if os.getenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_AUTO_REFRESH_ENABLED") != "true" or not catalog.enabled():
        return "disabled"
    plan = validate_plan(plan)
    now = now or _now()
    prop = os.getenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", "").strip()
    config = load_beds24_settings(db)
    row = _row(db)
    old_raw = row.value_json if row else None
    previous = _load_raw(old_raw)
    # Never supersede a different/new manual approval or clear a deliberate
    # prior hold; require a protected fresh review and plan replacement.
    if row is not None and (not _matches(previous, plan) or previous.get("invalidated_at") is not None):
        return "hold_review"
    if (prop != plan["property_id"] or os.getenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED") != "true" or
            catalog._fingerprint(config, prop) != plan["map_fingerprint"]):
        return _hold(db, old_raw, plan)
    stamp = _stamp(previous)
    if row is not None and (stamp is None or stamp > now):
        return "hold_review"
    if stamp is not None and now - stamp < DUE:
        return "fresh_skip"
    try:
        proof = catalog.read_proof(db, expected_property=prop, virtual_rooms=plan["virtual_rooms"],
                                   dependency_physical_rooms=plan["dependency_physical_rooms"])
    except catalog.CatalogTransient:
        # No cache write on a temporary provider/transport outage; TTL applies.
        return "transient_unavailable"
    except catalog.CatalogUnavailable:
        return _hold(db, old_raw, plan)
    if (proof.get("map_fingerprint") != plan["map_fingerprint"] or
            proof.get("catalog_fingerprint") != plan["catalog_fingerprint"] or
            _digest(proof.get("rooms")) != plan["projection_fingerprint"] or
            _counts(proof["rooms"]) != (plan["expected_physical"], plan["expected_virtual"])):
        return _hold(db, old_raw, plan)
    db.expire_all()
    current = load_beds24_settings(db)
    active = {r.id for r in db.query(Room.id).filter(Room.is_active.is_(True)).all()}
    if (catalog._fingerprint(current, prop) != plan["map_fingerprint"] or
            any(e["local_room_id"] not in active for e in proof["rooms"].values())):
        return _hold(db, old_raw, plan)
    # Exact compare-and-set under DB lock. A concurrent operator update or
    # another refresh wins; never overwrite it with a stale provider read.
    row = _row(db, lock=True)
    if (row.value_json if row else None) != old_raw:
        db.rollback()
        return "superseded"
    if stamp is not None and _stamp(proof) <= stamp:
        db.rollback()
        return "hold_review"
    if row is None:
        row = SystemSetting(key=catalog.CACHE_KEY)
    row.value_json = json.dumps(proof, sort_keys=True, separators=(",", ":"))
    row.updated_by = "protected-room-catalog-recurring-refresh"
    db.add(row)
    db.commit()
    return "refreshed"
