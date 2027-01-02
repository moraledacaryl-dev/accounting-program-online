"""Bounded, date-scoped booked physical room proof; no booking or finance writes."""
from datetime import datetime, timedelta, timezone
import json
import os
import re
import time
from zoneinfo import ZoneInfo

from app.models.entities import Room, SystemSetting
from app.services.beds24_service import load_beds24_settings
from app.services import reception_room_catalog as catalog
from app.services.reception_beds24_schedule import (
    API, MAX_SECONDS, MAX_PAGES, MAX_ROWS, STATUSES, SUB_STATUSES,
    CANCELLED_SUB_STATUSES, AMBIGUOUS_ACTIVE_SUB_STATUSES,
    _get, _next_page, _date, ScheduleUnavailable,
)

CACHE_KEY = "parent_booked_room_proof_v1"
DUE = timedelta(minutes=5)
TTL = timedelta(minutes=10)
ZONE = ZoneInfo("Asia/Manila")
HEX = re.compile(r"[a-f0-9]{64}\Z")
# Existing Accounting mirror excludes these explicit negative textual codes.
# They are not alternate positive status evidence. A mixed primary/secondary
# report cannot certify a complete list of today's confirmed bookings.
NON_BOOKED_CODES = frozenset({
    "cancelled", "canceled", "noshow", "no_show", "cancelledbyguest", "cancelledbyhost",
    "black", "blocked", "blackout", "out_of_service", "outofservice",
    "allotment", "waitlist", "nonpayment", "request", "inquiry",
})


class ProofUnavailable(ValueError):
    """Do not log provider content, guest identity or credentials."""


def enabled():
    return os.getenv("ACCOUNTING_PARENT_BOOKED_ROOM_PROOF_ENABLED") == "true"


def _now():
    return datetime.now(timezone.utc)


def _json(raw):
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _stamp(value):
    try:
        dt = datetime.fromisoformat(value)
        return dt if dt.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def _row(db, *, lock=False):
    query = db.query(SystemSetting).filter_by(key=CACHE_KEY).populate_existing()
    return (query.with_for_update() if lock else query).one_or_none()


def _catalog_context(db, prop, config, now):
    raw = db.query(SystemSetting.value_json).filter(SystemSetting.key == catalog.CACHE_KEY).scalar()
    evidence = _json(raw)
    verified = catalog._parse_cache(raw, prop, config, now)
    graph = evidence.get("catalog_fingerprint")
    if (not verified or type(evidence.get("source_product_count")) is not int
            or evidence["source_product_count"] != len(verified)
            or not isinstance(graph, str) or not HEX.fullmatch(graph)):
        raise ProofUnavailable("Complete verified catalog unavailable")
    active = {r.id for r in db.query(Room.id).filter(Room.is_active.is_(True)).all()}
    if any(entry["local_room_id"] not in active for entry in verified.values()):
        raise ProofUnavailable("Room mapping requires review")
    return verified, evidence


def _project_item(item, prop, today):
    """Retain only fields needed for deterministic, privacy-minimal proof."""
    if not isinstance(item, dict) or catalog._id(item.get("propertyId")) != prop:
        raise ProofUnavailable("Invalid property or booking shape")
    bid = catalog._id(item.get("id"))
    if not bid:
        raise ProofUnavailable("Invalid booking identity")
    try:
        arrival, departure = _date(item.get("arrival")), _date(item.get("departure"))
    except ScheduleUnavailable:
        raise ProofUnavailable("Invalid stay dates") from None
    if arrival > departure or arrival > today + timedelta(days=1) or departure < today:
        raise ProofUnavailable("Date query returned unexpected booking")
    status, sub = item.get("status"), item.get("subStatus")
    if not isinstance(status, str) or not isinstance(sub, str) or status not in STATUSES or sub not in SUB_STATUSES:
        raise ProofUnavailable("Unknown provider status")
    overnight = arrival <= today < departure
    booked = overnight and status in {"confirmed", "new"} and sub not in CANCELLED_SUB_STATUSES
    if booked and sub in AMBIGUOUS_ACTIVE_SUB_STATUSES:
        raise ProofUnavailable("Booking status requires review")
    secondary = item.get("statusCode")
    if booked and isinstance(secondary, str) and secondary.strip().lower() in NON_BOOKED_CODES:
        raise ProofUnavailable("Contradictory booking status requires review")
    # Tentative request, inquiry, blackout and cancellations are not booked stays.
    rid, uid, qty = None, None, None
    if booked:
        rid, uid = catalog._id(item.get("roomId")), catalog._id(item.get("unitId"))
        qty = item.get("roomQty")
        if not rid or not uid or type(qty) is not int or qty != 1:
            raise ProofUnavailable("Unresolved booking unit or quantity")
    return bid, (arrival.isoformat(), departure.isoformat(), status, sub, booked, rid, uid, qty)


def _pages(token, prop, day, deadline):
    records, counts = {}, []
    for page in range(1, MAX_PAGES + 1):
        # Explicit Manila calendar boundaries. Provider Swagger specifies
        # arrivalTo=before, departureFrom=after; a provider inclusive boundary
        # can only add extra checkout/next-day rows, which are excluded locally.
        params = [
            ("propertyId", prop),
            ("arrivalTo", (day + timedelta(days=1)).isoformat()),
            ("departureFrom", day.isoformat()),
            *[("status", status) for status in STATUSES],
            ("includeBookingGroup", "false"), ("includeInvoiceItems", "false"),
            ("includeInfoItems", "false"), ("includeGuests", "false"), ("page", page),
        ]
        raw = _get("/bookings", token, params, deadline)
        if not isinstance(raw, dict) or raw.get("success") is not True or raw.get("type") != "booking":
            raise ProofUnavailable("Invalid provider result")
        meta, items, count = raw.get("pages"), raw.get("data"), raw.get("count")
        if (not isinstance(meta, dict) or type(meta.get("nextPageExists")) is not bool
                or not isinstance(items, list) or type(count) is not int or not len(items) <= count <= MAX_ROWS
                or len(records) + len(items) > MAX_ROWS):
            raise ProofUnavailable("Invalid pagination metadata")
        counts.append((count, len(items)))
        for item in items:
            identity, minimal = _project_item(item, prop, day)
            if identity in records:
                raise ProofUnavailable("Repeated booking during pagination")
            records[identity] = minimal
        if meta["nextPageExists"]:
            if not items or page == MAX_PAGES:
                raise ProofUnavailable("Incomplete booking pages")
            _next_page(meta.get("nextPageLink"), page + 1)
        else:
            if meta.get("nextPageLink") not in (None, "") or (page > 1 and not items):
                raise ProofUnavailable("Unexpected final booking page")
            if not (all(c == n for c, n in counts) or all(c == len(records) for c, _ in counts)):
                raise ProofUnavailable("Incomplete booking count")
            return records, page
    raise ProofUnavailable("Booking page limit reached")


def _physical_ids(records, verified, evidence, config):
    chosen = set()
    graph = evidence.get("virtual_components")
    for value in records.values():
        _, _, _, _, booked, rid, uid, _ = value
        if not booked:
            continue
        entry = verified.get(rid)
        if (not entry or uid != entry["unit_id"]
                or config.get("room_map_by_room_id", {}).get(rid) != entry["local_room_id"]
                or config.get("room_map_by_unit_id", {}).get(uid, entry["local_room_id"]) != entry["local_room_id"]):
            raise ProofUnavailable("Booking room mapping requires review")
        if entry["kind"] == "physical":
            ids = {entry["local_room_id"]}
        else:
            components = graph.get(rid) if isinstance(graph, dict) else None
            if (not isinstance(components, list) or len(components) < 2
                    or not all(isinstance(x, str) and x in verified and verified[x]["kind"] == "physical" for x in components)
                    or len(set(components)) != len(components)):
                raise ProofUnavailable("Combined-room mapping requires review")
            ids = {verified[x]["local_room_id"] for x in components}
            if len(ids) != len(components):
                raise ProofUnavailable("Ambiguous physical room mapping")
        chosen.update(ids)
    return sorted(chosen)


def pull(token, prop, verified, evidence, config, *, now=None):
    start = now or _now()
    day = start.astimezone(ZONE).date()
    deadline = time.monotonic() + MAX_SECONDS
    records, pages = _pages(token, prop, day, deadline)
    if pages > 1:
        second, second_pages = _pages(token, prop, day, deadline)
        if pages != second_pages or records != second:
            raise ProofUnavailable("Booking pages changed while reading")
    chosen = _physical_ids(records, verified, evidence, config)
    end = _now()
    if end < start or end.astimezone(ZONE).date() != day or time.monotonic() > deadline:
        raise ProofUnavailable("Booking source crossed date or timeout")
    return {"business_date": day.isoformat(), "property_id": prop,
            "observed_at": start.isoformat(), "finished_at": end.isoformat(),
            "map_fingerprint": evidence["map_fingerprint"],
            "catalog_fingerprint": evidence["catalog_fingerprint"],
            "physical_ids": chosen}


def _guard(db):
    prop = os.getenv("ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID", "").strip()
    config = load_beds24_settings(db)
    token = config.get("access_token")
    if (not catalog._id(prop) or os.getenv("ACCOUNTING_PARENT_ROOM_REGISTRY_PROPERTY_ID") != prop
            or not catalog.enabled() or os.getenv("ACCOUNTING_PARENT_ROOM_REGISTRY_ENABLED") != "true"
            or os.getenv("ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED") != "true"
            or not config.get("enabled") or str(config.get("api_base_url", "")).rstrip("/") != API
            or not isinstance(token, str) or len(token) < 16 or not re.fullmatch(r"[!-~]+", token)):
        raise ProofUnavailable("Existing scoped Accounting provider connection unavailable")
    return prop, config, token


def _write(row, data, db):
    row.value_json = json.dumps(data, sort_keys=True, separators=(",", ":"))
    row.updated_by = "protected-parent-booked-room-proof"
    db.add(row)
    db.commit()


def refresh_due(db, *, now=None):
    """Worker only. Cache attempt marker bounds failed retries, even on outage."""
    if not enabled():
        return "disabled"
    now = now or _now()
    prop, config, token = _guard(db)
    verified, evidence = _catalog_context(db, prop, config, now)
    row = _row(db, lock=True)
    current = _json(row.value_json if row else None)
    last = _stamp(current.get("last_attempt_at"))
    if last and (last > now or now - last < DUE):
        db.rollback()
        return "fresh_skip"
    if row is None:
        row = SystemSetting(key=CACHE_KEY)
    marker = now.isoformat()
    current["last_attempt_at"] = marker
    current["last_attempt_state"] = "pending"
    _write(row, current, db)
    try:
        proof = pull(token, prop, verified, evidence, config, now=now)
        db.expire_all()
        current_prop, current_config, _ = _guard(db)
        latest, latest_evidence = _catalog_context(db, current_prop, current_config, _now())
        if (current_prop != prop or latest != verified
                or any(latest_evidence.get(k) != evidence.get(k) for k in ("map_fingerprint", "catalog_fingerprint"))):
            raise ProofUnavailable("Room proof changed during provider read")
    except (ScheduleUnavailable, ProofUnavailable):
        row = _row(db, lock=True)
        existing = _json(row.value_json if row else None)
        if row and existing.get("last_attempt_at") == marker:
            existing["last_attempt_state"] = "failed"
            _write(row, existing, db)
        else:
            db.rollback()
        return "unavailable"
    row = _row(db, lock=True)
    existing = _json(row.value_json if row else None)
    if row is None or existing.get("last_attempt_at") != marker:
        db.rollback()
        return "superseded"
    existing.update({"proof": proof, "last_attempt_state": "verified"})
    _write(row, existing, db)
    return "refreshed"


def read_cached(db, prop, now, verified, evidence, names_by_id, *, complete):
    """Read-only, viewer-driven requests never call Beds24 or change this cache."""
    if not complete:
        return None
    row = _row(db)
    data = _json(row.value_json if row else None)
    proof = data.get("proof")
    if (not isinstance(proof, dict) or proof.get("property_id") != prop
            or proof.get("business_date") != now.astimezone(ZONE).date().isoformat()
            or any(proof.get(k) != evidence.get(k) for k in ("map_fingerprint", "catalog_fingerprint"))):
        return None
    start, end = _stamp(proof.get("observed_at")), _stamp(proof.get("finished_at"))
    ids = proof.get("physical_ids")
    expected = {entry["local_room_id"] for entry in verified.values() if entry["kind"] == "physical"}
    if (not start or not end or not start <= end <= now
            or start.astimezone(ZONE).date() != now.astimezone(ZONE).date()
            or end.astimezone(ZONE).date() != now.astimezone(ZONE).date()
            or end - start > timedelta(seconds=MAX_SECONDS)
            or not isinstance(ids, list) or not all(type(x) is int for x in ids)
            or len(ids) != len(set(ids)) or not set(ids) <= expected <= names_by_id.keys()):
        return None
    labels = [names_by_id[x] for x in ids]
    if not all(labels) or len({label.casefold() for label in labels}) != len(labels):
        return None
    stale = now - start >= TTL or data.get("last_attempt_state") != "verified"
    return {"coverage": "verified_booked_physical_rooms", "state": "stale" if stale else "verified",
            "count": len(ids), "names": sorted(labels, key=str.casefold), "verified_at": start.isoformat()}
