"""Private, short-lived proof of existing Beds24 room mappings.

The catalog is read only by an explicitly authorized operator, never by a
Reception page request. Store only scoped source IDs, classification, local
mapping IDs and a fingerprint, not provider names, unit notes or credentials.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import time

from app.models.entities import Room, SystemSetting
from app.services.beds24_service import load_beds24_settings
from app.services.reception_beds24_schedule import API, MAX_SECONDS, ScheduleUnavailable, _get

CACHE_KEY = "reception_room_catalog_evidence_v1"
TTL = timedelta(hours=24)
MAX_PRODUCTS = 512
ID = re.compile(r"[1-9][0-9]{0,19}\Z")


class CatalogUnavailable(ValueError):
    """Sanitized unavailable result; never disclose provider responses."""


class CatalogTransient(CatalogUnavailable):
    """Transport/provider unavailable; existing evidence keeps original expiry."""


def enabled():
    return os.getenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED") == "true"


def _id(value):
    if type(value) is int:
        value = str(value)
    return value if isinstance(value, str) and ID.fullmatch(value) else None


def _fingerprint(config, prop):
    value = {
        "scope": prop,
        "room": config.get("room_map_by_room_id", {}),
        "unit": config.get("room_map_by_unit_id", {}),
        "property": config.get("property_map_by_id", {}),
        "origin": str(config.get("api_base_url", "")).rstrip("/"),
        "integration_enabled": config.get("enabled") is True,
    }
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _deps(row):
    data = row.get("dependencies")
    if not isinstance(data, dict) or data.get("includeSubDependencies") is not False:
        raise CatalogUnavailable("Dependency fields are unavailable")
    combination = data.get("combinationLogic")
    assign = data.get("assignBookingsTo")
    if not isinstance(combination, dict) or combination.get("type") not in {"allRoomsAvailable", "sumAllBookings"}:
        raise CatalogUnavailable("Unsupported dependency logic")
    if not isinstance(assign, dict) or assign.get("type") != "thisRoom":
        raise CatalogUnavailable("Unsupported booking assignment")
    dep = []
    for n in range(1, 13):
        key = f"dependentRoomId{n}"
        include = f"includeBookingsRoomId{n}"
        if key not in data or include not in data or data[include] is not None:
            raise CatalogUnavailable("Unsupported dependency fields")
        value = data[key]
        if value is not None:
            source = _id(value)
            if not source or source in dep:
                raise CatalogUnavailable("Ambiguous dependency")
            dep.append(source)
    return frozenset(dep), combination["type"]


def _catalog_fingerprint(prop, by_room, deps):
    # Names/notes and guest/payment information never enter the digest. Freeze
    # quantity, exact unit IDs, allocation and reviewed dependency semantics
    # for every observed product (including held products).
    canonical = []
    for rid, row in sorted(by_room.items()):
        units = row.get("units")
        unit_ids = sorted((_id(u.get("id")) or "") if isinstance(u, dict) else ""
                          for u in units) if isinstance(units, list) else None
        dep = deps.get(rid)
        if dep is None:
            # Unknown dependency data may not be unattended-approved. The
            # manual projection remains able to hold unsupported products.
            return None
        canonical.append({
            "room_id": rid, "qty": row.get("qty"), "unit_ids": unit_ids,
            "unit_allocation": row.get("unitAllocation"),
            "dependent_rooms": sorted(dep[0]), "dependency_logic": dep[1],
        })
    try:
        return hashlib.sha256(json.dumps({"property_id": prop, "products": canonical},
                                        sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError, OverflowError):
        return None


def project_catalog(payload, prop, config, active_room_ids, *, virtual_rooms=(), dependency_physical_rooms=(), now=None):
    """Certify only mapped, active, singleton products; ambiguous ones are held.

    Dependent products require explicit operator/owner-reviewed classification.
    Nothing derives 'virtual' from a label, blank unit name, or reciprocal edges.
    """
    now = now or datetime.now(timezone.utc)
    if not _id(prop) or not isinstance(payload, dict) or payload.get("success") is not True or payload.get("type") != "property":
        raise CatalogUnavailable("Property catalog unavailable")
    data = payload.get("data")
    pages = payload.get("pages")
    if not isinstance(data, list) or len(data) != 1 or type(payload.get("count")) is not int or payload["count"] != 1:
        raise CatalogUnavailable("Incomplete property catalog")
    # Do not certify from a paginated or truncated catalog.
    if (not isinstance(pages, dict) or pages.get("nextPageExists") is not False or
            pages.get("nextPageLink") not in (None, "")):
        raise CatalogUnavailable("Property catalog completeness unavailable")
    property_row = data[0]
    if not isinstance(property_row, dict) or _id(property_row.get("id")) != prop:
        raise CatalogUnavailable("Property catalog scope mismatch")
    products = property_row.get("roomTypes")
    if not isinstance(products, list) or not 0 < len(products) <= MAX_PRODUCTS:
        raise CatalogUnavailable("Property room inventory unavailable")

    by_room = {}
    deps = {}
    for row in products:
        if not isinstance(row, dict) or _id(row.get("propertyId")) != prop:
            raise CatalogUnavailable("Property room scope mismatch")
        rid = _id(row.get("id"))
        if not rid or rid in by_room:
            raise CatalogUnavailable("Duplicate or invalid source room")
        by_room[rid] = row
        # Unknown/complex dependency metadata should not certify that product.
        try:
            deps[rid] = _deps(row)
        except CatalogUnavailable:
            deps[rid] = None

    virtual = frozenset(_id(v) for v in virtual_rooms)
    dependent_physical = frozenset(_id(v) for v in dependency_physical_rooms)
    if (None in virtual or None in dependent_physical or virtual & dependent_physical or
            not (virtual | dependent_physical) <= by_room.keys()):
        raise CatalogUnavailable("Reviewed room classifications do not match this property")

    room_map = config.get("room_map_by_room_id") or {}
    unit_map = config.get("room_map_by_unit_id") or {}
    local_counts = Counter(room_map.values())
    evidence = {}
    for rid, row in by_room.items():
        local = room_map.get(rid)
        # The existing settings map is global: reject duplicate local targets.
        if type(local) is not int or local not in active_room_ids or local_counts[local] != 1:
            continue
        units, qty = row.get("units"), row.get("qty")
        if (type(qty) is not int or qty != 1 or not isinstance(units, list) or len(units) != 1 or
                not isinstance(units[0], dict) or not _id(units[0].get("id")) or row.get("unitAllocation") != "perBooking"):
            continue
        uid = _id(units[0]["id"])
        if uid in unit_map and unit_map[uid] != local:
            continue
        dep = deps[rid]
        if dep is None:
            continue
        dependent, logic = dep
        if rid in dependent or not dependent <= by_room.keys():
            continue
        if rid in virtual:
            if (logic != "allRoomsAvailable" or len(dependent) < 2 or not dependent <= dependent_physical or
                    not all(deps.get(component) is not None and rid in deps[component][0] for component in dependent)):
                raise CatalogUnavailable("Reviewed virtual dependencies no longer match")
            kind = "virtual"
        elif rid in dependent_physical:
            # A physical component can be reciprocal with a reviewed virtual
            # product, but it must be explicitly classified, not inferred.
            if (logic != "allRoomsAvailable" or not dependent or
                    not dependent <= (virtual | dependent_physical) or
                    not any(v in dependent and deps.get(v) is not None and rid in deps[v][0] for v in virtual)):
                raise CatalogUnavailable("Reviewed physical dependencies no longer match")
            kind = "physical"
        elif dependent:
            continue
        else:
            kind = "physical"
        evidence[rid] = {"unit_id": uid, "local_room_id": local, "kind": kind}

    # A reviewed combination and every explicitly reviewed component must
    # resolve together. Do not leave half-certified dependencies after drift.
    if not (virtual | dependent_physical) <= evidence.keys():
        raise CatalogUnavailable("Reviewed room classifications could not be certified")
    if not evidence:
        raise CatalogUnavailable("No explicit singleton mappings certified")
    return {"version": 1, "property_id": prop, "verified_at": now.isoformat(),
            "map_fingerprint": _fingerprint(config, prop), "rooms": evidence,
            "catalog_fingerprint": _catalog_fingerprint(prop, by_room, deps),
            # Parent registry readers may claim a complete total only when
            # every product in the official complete property response is certified.
            "source_product_count": len(by_room),
            # Retain only already reviewed physical dependency IDs; historic
            # certificates without this field cannot expand a combined product.
            "virtual_components": {rid: sorted(deps[rid][0]) for rid in virtual}}


def _parse_cache(value, prop, config, now):
    try:
        data = json.loads(value or "{}")
        if (not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1 or
                data.get("property_id") != prop or data.get("map_fingerprint") != _fingerprint(config, prop) or
                data.get("invalidated_at") is not None):
            return {}
        stamp = datetime.fromisoformat(data["verified_at"])
        if stamp.tzinfo is None or not timedelta() <= now - stamp < TTL:
            return {}
        rooms = data.get("rooms")
        if not isinstance(rooms, dict) or not 0 < len(rooms) <= MAX_PRODUCTS:
            return {}
        targets = set()
        for rid, entry in rooms.items():
            if (not _id(rid) or not isinstance(entry, dict) or set(entry) != {"unit_id", "local_room_id", "kind"} or
                    not _id(entry["unit_id"]) or type(entry["local_room_id"]) is not int or
                    entry["local_room_id"] != config["room_map_by_room_id"].get(rid) or
                    entry["local_room_id"] in targets or entry["kind"] not in {"physical", "virtual"}):
                return {}
            targets.add(entry["local_room_id"])
        return rooms
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return {}


def _previous_virtual_holds(value, prop, now):
    """A stale reviewed virtual classification may only suppress a claim.

    Never reuse its local mapping or unit assignment; fresh certification is
    still required for positive evidence. The flag-off path remains legacy.
    """
    try:
        data = json.loads(value or "{}")
        if (not isinstance(data, dict) or type(data.get("version")) is not int or
                data["version"] != 1 or data.get("property_id") != prop):
            return set()
        stamp = datetime.fromisoformat(data["verified_at"])
        rooms = data.get("rooms")
        if (stamp.tzinfo is None or stamp > now or not isinstance(rooms, dict) or
                not 0 < len(rooms) <= MAX_PRODUCTS):
            return set()
        # A confirmed drift marker also suppresses all formerly certified
        # physical-unit claims until an explicit protected re-verification.
        # Never use an invalidated cache for positive mapping.
        hold_all = False
        if data.get("invalidated_at") is not None:
            invalidated = datetime.fromisoformat(data["invalidated_at"])
            hold_all = invalidated.tzinfo is not None and invalidated <= now
        return {rid for rid, entry in rooms.items()
                if _id(rid) and isinstance(entry, dict) and
                set(entry) == {"unit_id", "local_room_id", "kind"} and
                _id(entry["unit_id"]) and type(entry["local_room_id"]) is int and
                entry["kind"] in {"physical", "virtual"} and
                (hold_all or entry["kind"] == "virtual")}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return set()


def cached_room_catalog(db, prop, config, now, *, include_virtual_holds=False):
    if not enabled() or not config.get("enabled"):
        return ({}, set()) if include_virtual_holds else {}
    row = db.query(SystemSetting).filter_by(key=CACHE_KEY).one_or_none()
    value = row.value_json if row else None
    catalog = _parse_cache(value, prop, config, now)
    if include_virtual_holds:
        return catalog, _previous_virtual_holds(value, prop, now)
    return catalog


def read_proof(db, *, expected_property, virtual_rooms=(), dependency_physical_rooms=()):
    """One bounded, property-scoped GET; no writes or token refresh."""
    prop = os.getenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", "").strip()
    if (os.getenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED") != "true" or
            not _id(prop) or expected_property != prop):
        raise CatalogUnavailable("Existing Reception property mirror is not enabled and scoped")
    config = load_beds24_settings(db)
    token = config.get("access_token")
    if (not config.get("enabled") or str(config.get("api_base_url", "")).rstrip("/") != API or
            not isinstance(token, str) or len(token) < 16 or not re.fullmatch(r"[!-~]+", token)):
        raise CatalogTransient("Existing authorized Accounting provider access unavailable")
    # Timestamp evidence before the provider request, not after it. A slow
    # earlier read must not clear a later confirmed invalidation.
    started_at = datetime.now(timezone.utc)
    deadline = time.monotonic() + MAX_SECONDS
    try:
        payload = _get("/properties", token, [("id", prop), ("includeAllRooms", "true")], deadline)
    except ScheduleUnavailable:
        raise CatalogTransient("Provider property catalog unavailable") from None
    active = {row.id for row in db.query(Room.id).filter(Room.is_active.is_(True)).all()}
    proof = project_catalog(payload, prop, config, active, virtual_rooms=virtual_rooms,
                            dependency_physical_rooms=dependency_physical_rooms, now=started_at)
    # Fail if settings changed while provider data was retrieved. Do not write
    # or refresh credentials, bookings, rooms, payments, sync state, or folios.
    db.expire_all()
    if _fingerprint(load_beds24_settings(db), prop) != proof["map_fingerprint"]:
        raise CatalogUnavailable("Mapping settings changed during verification")
    return proof


def capture(db, *, expected_property, virtual_rooms=(), dependency_physical_rooms=(),
            apply=False, expected_physical=None, expected_virtual=None):
    """Protected operator invocation. Default is a read-only dry run."""
    # Read the hold marker before the provider call when we intend to apply.
    # A newly committed hold must win even if wall-clock ordering is ambiguous.
    observed_hold = None
    if apply:
        observed = db.query(SystemSetting.value_json).filter(SystemSetting.key == CACHE_KEY).one_or_none()
        try:
            initial = json.loads(observed.value_json if observed else "{}")
            observed_hold = initial.get("invalidated_at") if isinstance(initial, dict) else None
        except (ValueError, TypeError):
            pass
    proof = read_proof(db, expected_property=expected_property, virtual_rooms=virtual_rooms,
                       dependency_physical_rooms=dependency_physical_rooms)
    physical = sum(e["kind"] == "physical" for e in proof["rooms"].values())
    virtual = sum(e["kind"] == "virtual" for e in proof["rooms"].values())
    if apply and (expected_physical != physical or expected_virtual != virtual):
        raise CatalogUnavailable("Explicit expected catalog counts do not match; no cache written")
    if apply:
        row = db.query(SystemSetting).filter_by(key=CACHE_KEY).populate_existing().with_for_update().one_or_none()
        if row is None:
            row = SystemSetting(key=CACHE_KEY)
        else:
            existing = None
            try:
                existing = json.loads(row.value_json or "{}")
                previous = datetime.fromisoformat(existing.get("verified_at", ""))
            except (ValueError, TypeError, AttributeError):
                previous = None
            proof_stamp = datetime.fromisoformat(proof["verified_at"])
            if previous is not None and previous.tzinfo is not None and previous > proof_stamp:
                raise CatalogUnavailable("A newer room catalog has already been verified")
            # An operator may explicitly re-certify changed source evidence,
            # but a previously running provider read cannot clear a newer
            # confirmed hold. Read the marker under the same cache row lock.
            if isinstance(existing, dict) and existing.get("invalidated_at") is not None:
                try:
                    invalidated = datetime.fromisoformat(existing["invalidated_at"])
                    if invalidated.tzinfo is None:
                        raise ValueError
                except (ValueError, TypeError):
                    raise CatalogUnavailable("Current room catalog hold timestamp unavailable") from None
                if existing["invalidated_at"] != observed_hold or invalidated >= proof_stamp:
                    raise CatalogUnavailable("A newer room catalog hold requires a fresh verification")
        row.value_json = json.dumps(proof, sort_keys=True, separators=(",", ":"))
        row.updated_by = "protected-room-catalog-verification"
        db.add(row)
        db.commit()
    return {"physical": physical, "virtual": virtual,
            "verified_at": proof["verified_at"], "cached": bool(apply)}
