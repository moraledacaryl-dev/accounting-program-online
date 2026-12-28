"""Bounded, read-only Beds24 V2 schedule aggregation.

No existing mirror sync, token refresh, persisted cache, booking mutation, or
guest/folio data projection. A successful read describes scheduled booking groups,
not confirmed physical arrival, departure, or guest occupancy.
"""
import json
from http.client import HTTPException as HTTPTransportError
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo

API = "https://beds24.com/api/v2"
PROPERTY_TZ = ZoneInfo("Asia/Manila")
MAX_PAGES = 12
MAX_ROWS = 1200
MAX_BODY = 1024 * 1024
MAX_SECONDS = 25
STATUSES = ("confirmed", "new", "request", "cancelled", "black", "inquiry")
SUB_STATUSES = {"actionRequired", "allotment", "cancelledByGuest", "cancelledByHost",
                "noShow", "waitlist", "walkin", "none", "nonPayment"}
CANCELLED_SUB_STATUSES = {"cancelledByGuest", "cancelledByHost", "noShow"}
AMBIGUOUS_ACTIVE_SUB_STATUSES = {"allotment", "waitlist", "nonPayment"}


class ScheduleUnavailable(ValueError):
    """Fail closed without returning upstream body, IDs, or credentials."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _now():
    return datetime.now(timezone.utc)


PARENT_INVENTORY_PATHS = ("/inventory/rooms/unitBookings", "/inventory/rooms/availability", "/inventory/rooms/calendar")


def _validate_parent_inventory_params(path, params):
    # Only exact currently requested business night and one approved property.
    # Explicit room IDs and no redirects, overrides, pricing, multiple dates
    # or arbitrary query parameters. This is an operator-only probe.
    try:
        values = {}
        for key, value in params:
            values.setdefault(key, []).append(value)
        fields = {"propertyId", "roomId", "startDate", "endDate", "page"}
        if path == "/inventory/rooms/calendar":
            fields |= {"includeNumAvail", "includeOverride"}
            if values.get("includeNumAvail") != ["true"] or values.get("includeOverride") != ["true"]:
                raise ScheduleUnavailable()
        if set(values) != fields or values["propertyId"] != ["253718"] or values["page"] != [1]:
            raise ScheduleUnavailable()
        ids = values["roomId"]
        today = _now().astimezone(PROPERTY_TZ).date().isoformat()
        if (not 1 <= len(ids) <= 512 or len(set(ids)) != len(ids)
                or not all(isinstance(x,str) and re.fullmatch(r"[1-9][0-9]{0,19}",x) for x in ids)
                or values["startDate"] != [today] or values["endDate"] != [today]):
            raise ScheduleUnavailable()
    except (TypeError, ValueError, KeyError):
        raise ScheduleUnavailable() from None


def _get(path, token, params, deadline):
    if path in PARENT_INVENTORY_PATHS:
        _validate_parent_inventory_params(path, params)
    elif path not in ("/authentication/details", "/bookings", "/properties"):
        raise ScheduleUnavailable()
    if path == "/properties":
        # Catalog verification must never read multiple or unscoped properties,
        # even if a future caller supplies a broader query by mistake.
        try:
            if (len(params) != 2 or params[0][0] != "id" or
                    not isinstance(params[0][1], str) or not re.fullmatch(r"[1-9][0-9]{0,19}", params[0][1]) or
                    tuple(params[1]) != ("includeAllRooms", "true")):
                raise ScheduleUnavailable()
        except (TypeError, IndexError, KeyError):
            raise ScheduleUnavailable() from None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ScheduleUnavailable()
    query = urlencode(params, doseq=True)
    url = API + path + ("?" + query if query else "")
    req = Request(url, method="GET", headers={"token": token, "Accept": "application/json", "Accept-Encoding": "identity"})
    try:
        # Exact fixed provider URL, validated TLS defaults, no redirects or
        # ambient proxy credential routing. Never follow returned nextPageLink.
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        with opener.open(req, timeout=min(3.0, remaining)) as response:
            if (response.status != 200 or response.headers.get_content_type() != "application/json"
                    or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                raise ScheduleUnavailable()
            size = response.headers.get("Content-Length")
            if size is not None and (not size.isdecimal() or int(size) > MAX_BODY):
                raise ScheduleUnavailable()
            body = bytearray()
            while True:
                if time.monotonic() > deadline:
                    raise ScheduleUnavailable()
                # Each underlying read is socket-timeout bounded; check the
                # total budget between chunks so trickle responses cannot keep
                # an overall request alive indefinitely.
                chunk = response.read1(min(65536, MAX_BODY + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > MAX_BODY:
                    raise ScheduleUnavailable()
            if (size is not None and len(body) != int(size)) or time.monotonic() > deadline:
                raise ScheduleUnavailable()
            return json.loads(body)
    except (URLError, OSError, HTTPTransportError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise ScheduleUnavailable() from None


def _positive(value):
    if type(value) is not int or value < 1 or value > 2**63 - 1:
        raise ScheduleUnavailable()
    return value


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ScheduleUnavailable()
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ScheduleUnavailable() from None


def _authenticate(token, property_id, deadline):
    body = _get("/authentication/details", token, [], deadline)
    if not isinstance(body, dict) or body.get("validToken") is not True:
        raise ScheduleUnavailable()
    metadata = body.get("token")
    if not isinstance(metadata, dict):
        raise ScheduleUnavailable()
    scopes = metadata.get("scopes")
    if (not isinstance(scopes, list) or scopes != ["read:bookings"]
            or _positive(metadata.get("onlyPropertyId")) != property_id
            or metadata.get("linkedProperties") is not False
            or type(metadata.get("expiresIn")) is not int or metadata["expiresIn"] < MAX_SECONDS + 10):
        raise ScheduleUnavailable()


def _next_page(link, expected):
    """Validate page metadata; reconstruct provider request rather than follow."""
    if not isinstance(link, str) or not link or len(link) > 4096:
        raise ScheduleUnavailable()
    try:
        if link.startswith("beds24.com/") or link.startswith("api.beds24.com/"):
            link = "https://" + link
        parts = urlsplit(link)
        if parts.fragment or parts.username or parts.password or parts.port not in (None, 443):
            raise ScheduleUnavailable()
        if parts.netloc:
            if parts.scheme not in ("", "https") or (
                (parts.hostname, parts.path) not in (
                    ("beds24.com", "/api/v2/bookings"), ("api.beds24.com", "/v2/bookings")
                )
            ):
                raise ScheduleUnavailable()
        elif parts.scheme or parts.path not in ("", "/api/v2/bookings", "/v2/bookings", "bookings"):
            raise ScheduleUnavailable()
        values = parse_qs(parts.query, keep_blank_values=True, max_num_fields=100)
        if values.get("page") != [str(expected)]:
            raise ScheduleUnavailable()
    except (ValueError, TypeError, UnicodeError):
        raise ScheduleUnavailable() from None


@dataclass(frozen=True)
class _Booking:
    id: int
    room_id: int
    master: int
    members: frozenset[int]
    group_reported: bool
    arrival: date
    departure: date
    status: str
    sub_status: str
    # Optional exact source assignment for separately gated room inventory.
    unit_id: int | None = None
    room_qty: int | None = None

    @property
    def is_scheduled(self):
        if self.status not in ("confirmed", "new") or self.sub_status in CANCELLED_SUB_STATUSES:
            return False
        if self.sub_status in AMBIGUOUS_ACTIVE_SUB_STATUSES:
            raise ScheduleUnavailable()
        return True


def _safe_booking(value, property_id, day):
    if not isinstance(value, dict) or _positive(value.get("propertyId")) != property_id:
        raise ScheduleUnavailable()
    identity = _positive(value.get("id"))
    room = _positive(value.get("roomId"))
    arrival = _date(value.get("arrival"))
    departure = _date(value.get("departure"))
    # Official current filter includes both boundary dates.
    if not arrival <= day <= departure:
        raise ScheduleUnavailable()
    status = value.get("status")
    sub_status = value.get("subStatus")
    if not isinstance(status, str) or status not in STATUSES or not isinstance(sub_status, str) or sub_status not in SUB_STATUSES:
        raise ScheduleUnavailable()

    # includeBookingGroup=true supplies the authoritative group master/member
    # metadata. Missing or contradictory identity never becomes a single group.
    if "bookingGroup" not in value:
        raise ScheduleUnavailable()
    group = value["bookingGroup"]
    raw_master = value.get("masterId")
    if group is None:
        if raw_master is not None:
            raise ScheduleUnavailable()
        master, members, group_reported = identity, frozenset({identity}), False
    else:
        if not isinstance(group, dict):
            raise ScheduleUnavailable()
        master = _positive(group.get("master"))
        ids = group.get("ids")
        if not isinstance(ids, list) or len(ids) > MAX_ROWS:
            raise ScheduleUnavailable()
        ids = [_positive(member) for member in ids]
        if len(set(ids)) != len(ids):
            raise ScheduleUnavailable()
        if raw_master is not None and _positive(raw_master) != master:
            raise ScheduleUnavailable()
        if "masterId" in value and raw_master is None and identity != master:
            raise ScheduleUnavailable()
        members = frozenset([identity, master, *ids])
        if len(members) < 2:
            raise ScheduleUnavailable()
        group_reported = True
    unit = value.get("unitId")
    qty = value.get("roomQty")
    return _Booking(identity, room, master, members, group_reported, arrival, departure, status, sub_status,
                    unit if type(unit) is int and unit > 0 else None,
                    qty if type(qty) is int and qty > 0 else None)


def _read_pages(token, property_id, day, deadline):
    records = {}
    page_counts = []
    for page in range(1, MAX_PAGES + 1):
        params = [
            ("propertyId", property_id), ("filter", "current"),
            *[("status", status) for status in STATUSES],
            ("includeBookingGroup", "true"), ("includeInvoiceItems", "false"),
            ("includeInfoItems", "false"), ("includeGuests", "false"), ("page", page),
        ]
        raw = _get("/bookings", token, params, deadline)
        if not isinstance(raw, dict) or raw.get("success") is not True or raw.get("type") != "booking":
            raise ScheduleUnavailable()
        pages, data, count = raw.get("pages"), raw.get("data"), raw.get("count")
        if (not isinstance(pages, dict) or type(pages.get("nextPageExists")) is not bool
                or not isinstance(data, list) or type(count) is not int or count < len(data)
                or count > MAX_ROWS or len(records) + len(data) > MAX_ROWS):
            raise ScheduleUnavailable()
        # Count is not defined as page or total by the schema. The complete
        # read must be consistent under either supported interpretation.
        page_counts.append((count, len(data)))
        for item in data:
            booking = _safe_booking(item, property_id, day)
            # Repeated IDs across pages (even identical) may be paging drift.
            if booking.id in records:
                raise ScheduleUnavailable()
            records[booking.id] = booking
        if pages["nextPageExists"]:
            if not data or page == MAX_PAGES:
                raise ScheduleUnavailable()
            _next_page(pages.get("nextPageLink"), page + 1)
        else:
            if pages.get("nextPageLink") not in (None, "") or (page > 1 and not data):
                raise ScheduleUnavailable()
            if not (all(c == n for c, n in page_counts) or all(c == len(records) for c, n in page_counts)):
                raise ScheduleUnavailable()
            return records, page
    raise ScheduleUnavailable()


def _count_groups(records, day):
    # Build one consistent membership map across all pages, including group
    # members not currently in the overlap query (e.g. a later arrival).
    membership = {}
    group_members = {}
    for booking in records.values():
        if booking.group_reported:
            prior = group_members.setdefault(booking.master, booking.members)
            if prior != booking.members:
                raise ScheduleUnavailable()
        for member in booking.members:
            if member in membership and membership[member] != booking.master:
                raise ScheduleUnavailable()
            membership[member] = booking.master
        # A reported group cannot list an observed ungrouped member, even if
        # that member is the master. One group must not split into two counts.
        for member in booking.members:
            other = records.get(member)
            if other is not None and booking.group_reported and not other.group_reported:
                raise ScheduleUnavailable()
    arrived, departed, overnight = set(), set(), set()
    for booking in records.values():
        if not booking.is_scheduled:
            continue
        if booking.arrival == day:
            arrived.add(booking.master)
        if booking.departure == day:
            departed.add(booking.master)
        if booking.arrival <= day < booking.departure:
            overnight.add(booking.master)
    return {
        "scheduled_arrival_booking_groups": len(arrived),
        "scheduled_checkout_booking_groups": len(departed),
        "scheduled_overnight_booking_groups": len(overnight),
    }


def read_schedule_counts(token, property_id):
    start = _now()
    day = start.astimezone(PROPERTY_TZ).date()
    deadline = time.monotonic() + MAX_SECONDS
    _authenticate(token, property_id, deadline)
    records, pages = _read_pages(token, property_id, day, deadline)
    if pages > 1:
        # No pagination snapshot token is documented. A second complete pass
        # must match every sanitized booking and group fact when pagination
        # creates opportunity for concurrent insert/move/cancellation drift.
        second, second_pages = _read_pages(token, property_id, day, deadline)
        if pages != second_pages or records != second:
            raise ScheduleUnavailable()
    counts = _count_groups(records, day)
    end = _now()
    if end < start or end.astimezone(PROPERTY_TZ).date() != day or time.monotonic() > deadline:
        raise ScheduleUnavailable()
    return {
        "business_date": day.isoformat(), "timezone": "Asia/Manila", "property_scope_id": property_id,
        "coverage": "validated_paginated_scheduled_booking_groups",
        "source_read_started_at": start.isoformat(), "source_read_finished_at": end.isoformat(),
        **counts,
        "actual_arrival_booking_groups": None, "actual_checkout_booking_groups": None,
        "actual_in_house_guest_count": None,
    }
