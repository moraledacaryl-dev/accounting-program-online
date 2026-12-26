from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import reception_booking_schedule as api
from app.services import reception_beds24_schedule as source

NOW = datetime(2026, 12, 26, 16, 30, tzinfo=timezone.utc)  # Dec 27 Manila
KEY = "fictional-schedule-reception-key-72a92754eb"
TOKEN = "fictional-beds24-read-token-9d21cc"
PROPERTY = 123


def auth(**changes):
    return {"validToken": True, "token": {
        "scopes": ["read:bookings"], "onlyPropertyId": PROPERTY,
        "linkedProperties": False, "expiresIn": 3600, **changes,
    }}


def booking(identity, arrival="2026-12-27", departure="2026-12-29",
            status="confirmed", sub_status="none", master=None, ids=None, **changes):
    row = {
        "id": identity, "propertyId": PROPERTY, "roomId": 4, "arrival": arrival, "departure": departure,
        "status": status, "subStatus": sub_status, "masterId": master,
        "bookingGroup": None if master is None else {"master": master, "ids": ids or [identity, master]},
        # Upstream's unrelated fields must not be retained in output.
        "firstName": "private-fixture-guest", "price": 99199, "invoiceItems": [{"amount": 99211}],
    }
    return {**row, **changes}


def page(items, next_page=None, count=None):
    return {
        "success": True, "type": "booking", "count": len(items) if count is None else count,
        "data": items, "pages": {
            "nextPageExists": next_page is not None,
            **({"nextPageLink": f"https://beds24.com/api/v2/bookings?page={next_page}"} if next_page is not None else {}),
        },
    }


@pytest.fixture
def harness(monkeypatch):
    monkeypatch.setattr(source, "_now", lambda: NOW)
    calls = []
    def set_source(*results, details=None):
        pending = iter(results)
        def fake(path, token, params, deadline):
            assert token == TOKEN
            calls.append((path, params))
            if path == "/authentication/details":
                return auth() if details is None else details
            current = dict(params)
            assert current["propertyId"] == PROPERTY
            assert current["filter"] == "current"
            assert current["includeBookingGroup"] == "true"
            assert current["includeGuests"] == "false"
            assert current["includeInvoiceItems"] == "false" and current["includeInfoItems"] == "false"
            assert tuple(value for key, value in params if key == "status") == source.STATUSES
            try:
                result = next(pending)
            except StopIteration:
                pytest.fail("Unexpected extra provider request")
            if isinstance(result, Exception):
                raise result
            return result
        monkeypatch.setattr(source, "_get", fake)
        return calls
    return set_source


def test_one_page_scheduled_groups_not_physical_occupancy(harness):
    rows = [
        booking(10, master=10, ids=[11]),
        booking(11, master=10, ids=[10], roomId=5),
        booking(20, arrival="2026-12-24", departure="2026-12-27", status="new"),
        booking(30, arrival="2026-12-26", departure="2026-12-28"),
        booking(40, departure="2026-12-27"),  # same-day booking: both dates, no overnight
        booking(50, status="cancelled"), booking(60, status="new", sub_status="noShow"),
        booking(70, status="confirmed", sub_status="cancelledByGuest"),
        booking(80, status="request"), booking(90, status="inquiry"),
        booking(100, status="black"),
    ]
    calls = harness(page(rows))
    result = source.read_schedule_counts(TOKEN, PROPERTY)
    assert result == {
        "business_date": "2026-12-27", "timezone": "Asia/Manila", "property_scope_id": PROPERTY,
        "coverage": "validated_paginated_scheduled_booking_groups",
        "source_read_started_at": NOW.isoformat(), "source_read_finished_at": NOW.isoformat(),
        "scheduled_arrival_booking_groups": 2, "scheduled_checkout_booking_groups": 2,
        "scheduled_overnight_booking_groups": 2,
        "actual_arrival_booking_groups": None, "actual_checkout_booking_groups": None,
        "actual_in_house_guest_count": None,
    }
    assert [path for path, params in calls] == ["/authentication/details", "/bookings"]
    assert "private-fixture" not in str(result) and "99199" not in str(result)


def test_empty_verified_page_is_zero_scheduled_not_zero_guests(harness):
    harness(page([]))
    result = source.read_schedule_counts(TOKEN, PROPERTY)
    assert result["scheduled_arrival_booking_groups"] == result["scheduled_checkout_booking_groups"] == result["scheduled_overnight_booking_groups"] == 0
    assert result["actual_in_house_guest_count"] is None


def test_multi_page_group_dedup_and_second_pass(harness):
    first = page([booking(10, master=10, ids=[11])], 2, count=2)
    second = page([booking(11, master=10, ids=[10], roomId=5)], count=2)
    calls = harness(first, second, first, second)
    data = source.read_schedule_counts(TOKEN, PROPERTY)
    assert data["scheduled_arrival_booking_groups"] == data["scheduled_overnight_booking_groups"] == 1
    assert [dict(params).get("page") for path, params in calls if path == "/bookings"] == [1, 2, 1, 2]


def test_split_group_dates_count_once_per_applicable_metric(harness):
    harness(page([
        booking(10, master=10, ids=[11]),
        booking(11, master=10, ids=[10], arrival="2026-12-25", departure="2026-12-27"),
    ]))
    data = source.read_schedule_counts(TOKEN, PROPERTY)
    assert data["scheduled_arrival_booking_groups"] == data["scheduled_checkout_booking_groups"] == data["scheduled_overnight_booking_groups"] == 1


@pytest.mark.parametrize("metadata", [
    {"validToken": False},
    auth(onlyPropertyId=None), auth(onlyPropertyId=456), auth(onlyPropertyId=True),
    auth(scopes=["read:bookings", "write:bookings"]), auth(scopes=["read:bookings", "read:bookings-personal"]),
    auth(scopes=["read:properties"]), auth(linkedProperties=True), auth(expiresIn=1),
])
def test_token_scope_or_property_failure_blocks_booking_read(harness, metadata):
    calls = harness(details=metadata)
    with pytest.raises(source.ScheduleUnavailable):
        source.read_schedule_counts(TOKEN, PROPERTY)
    assert [path for path, params in calls] == ["/authentication/details"]


@pytest.mark.parametrize("row", [
    booking(10, propertyId=456), booking(10, id=True), booking(10, roomId=None),
    booking(10, arrival="2026-12-28"), booking(10, departure="2026-12-26"),
    booking(10, status="unexpected"), booking(10, subStatus="unexpected"),
    booking(10, sub_status="waitlist"), booking(10, master=10, ids=[11,11]),
    booking(10, bookingGroup={"master": 11, "ids": []}, masterId=10),
    {key: value for key, value in booking(10).items() if key != "bookingGroup"},
])
def test_malformed_or_ambiguous_booking_holds_whole_schedule(harness, row):
    harness(page([row]))
    with pytest.raises(source.ScheduleUnavailable):
        source.read_schedule_counts(TOKEN, PROPERTY)


@pytest.mark.parametrize("bad_page", [
    {"success": True, "type": "booking", "count": 1, "data": [booking(10)]},
    {**page([booking(10)]), "success": False},
    {**page([booking(10)]), "count": 0},
    {**page([booking(10)]), "count": 2},  # incomplete single page
    {**page([booking(10)]), "pages": {"nextPageExists": True, "nextPageLink": "https://evil.test/?page=2"}},
    {**page([booking(10)]), "pages": {"nextPageExists": True, "nextPageLink": "?page=1"}},
    {**page([booking(10)]), "pages": {"nextPageExists": True, "nextPageLink": "?page=2&page=2"}},
    {**page([booking(10)]), "pages": {"nextPageExists": "false"}},
    {**page([]), "pages": {"nextPageExists": True, "nextPageLink": "?page=2"}},
])
def test_missing_partial_malformed_or_looped_paging_holds(harness, bad_page):
    harness(bad_page)
    with pytest.raises(source.ScheduleUnavailable):
        source.read_schedule_counts(TOKEN, PROPERTY)


def test_cross_page_duplicate_and_changed_second_pass_hold(harness):
    a = page([booking(10)], 2)
    harness(a, page([booking(10)]))
    with pytest.raises(source.ScheduleUnavailable):
        source.read_schedule_counts(TOKEN, PROPERTY)
    b = page([booking(11)])
    harness(a, b, a, page([booking(11, departure="2026-12-30")]))
    with pytest.raises(source.ScheduleUnavailable):
        source.read_schedule_counts(TOKEN, PROPERTY)


def test_group_reference_conflict_holds(harness):
    harness(page([booking(10, master=10, ids=[11]), booking(11)]))
    with pytest.raises(source.ScheduleUnavailable):
        source.read_schedule_counts(TOKEN, PROPERTY)
    harness(page([booking(10, master=10, ids=[11,12]), booking(11, master=10, ids=[10])]))
    with pytest.raises(source.ScheduleUnavailable):
        source.read_schedule_counts(TOKEN, PROPERTY)


def test_page_cap_midnight_and_source_error_hold(harness, monkeypatch):
    monkeypatch.setattr(source, "MAX_PAGES", 1)
    harness(page([booking(10)], 2))
    with pytest.raises(source.ScheduleUnavailable):
        source.read_schedule_counts(TOKEN, PROPERTY)
    harness(source.ScheduleUnavailable())
    with pytest.raises(source.ScheduleUnavailable):
        source.read_schedule_counts(TOKEN, PROPERTY)
    harness(page([]))
    times = iter([NOW, datetime(2026, 12, 27, 16, 0, tzinfo=timezone.utc)])
    monkeypatch.setattr(source, "_now", lambda: next(times))
    with pytest.raises(source.ScheduleUnavailable):
        source.read_schedule_counts(TOKEN, PROPERTY)


def test_service_key_default_off_timezone_gate_and_generic_failure(monkeypatch):
    app = FastAPI()
    app.include_router(api.router)
    calls = []
    monkeypatch.setattr(api, "read_schedule_counts", lambda token, prop: calls.append((token, prop)) or {"available": True})
    values = {
        "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY": KEY,
        "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN": TOKEN,
        "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_ID": str(PROPERTY),
        "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE": "Asia/Manila",
        "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE_VERIFIED": "true",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_ENABLED", raising=False)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        headers = {"X-Reception-Schedule-Key": KEY}
        assert client.get("/booking-schedule", headers=headers).status_code == 503
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_ENABLED", "true")
        assert client.get("/booking-schedule").status_code == 401
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE_VERIFIED", "false")
        assert client.get("/booking-schedule", headers=headers).status_code == 503
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE_VERIFIED", "true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", KEY)
        assert client.get("/booking-schedule", headers=headers).status_code == 503
        assert calls == []
        monkeypatch.delenv("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY")
        for attribute in ("integration_secret", "integration_api_key", "integration_password"):
            with monkeypatch.context() as patch:
                patch.setattr(api.settings, attribute, "  " + KEY + "  ")
                assert client.get("/booking-schedule", headers=headers).status_code == 503
        response = client.get("/booking-schedule", headers=headers)
        assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
        assert calls == [(TOKEN, PROPERTY)]
        def fail(*args):
            raise source.ScheduleUnavailable("private token and guest data")
        monkeypatch.setattr(api, "read_schedule_counts", fail)
        response = client.get("/booking-schedule", headers=headers)
        assert response.status_code == 503 and response.json() == {"detail": "Reception booking schedule is unavailable"}


def test_transport_fixed_https_no_redirect_no_proxy_and_body_cap(monkeypatch):
    seen = []
    class Headers(dict):
        def get_content_type(self):
            return "application/json"
    class Response:
        status = 200
        headers = Headers()
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read1(self, amount):
            assert 0 < amount <= 65536
            return b"x" * amount
    class Opener:
        def open(self, req, timeout):
            seen.append((req, timeout))
            return Response()
    def make_opener(*handlers):
        assert isinstance(handlers[0], source.ProxyHandler) and handlers[0].proxies == {}
        assert isinstance(handlers[1], source._NoRedirect)
        return Opener()
    monkeypatch.setattr(source, "build_opener", make_opener)
    with pytest.raises(source.ScheduleUnavailable):
        source._get("/bookings", TOKEN, [("propertyId", PROPERTY), ("status", "confirmed"), ("status", "new")], source.time.monotonic()+20)
    req = seen[0][0]
    assert req.full_url.startswith(source.API+"/bookings?") and req.get_method()=="GET"
    assert parse_qs(urlsplit(req.full_url).query)["status"] == ["confirmed", "new"]
    assert TOKEN not in req.full_url and req.get_header("Token") == TOKEN
    assert source._NoRedirect().redirect_request(None,None,302,None,None,"https://evil.test") is None
    class Truncated(Response):
        headers = Headers({"Content-Length": "100"})
        chunks = iter([b"{}", b""])
        def read1(self, amount):
            return next(self.chunks)
    monkeypatch.setattr(Opener, "open", lambda self, req, timeout: Truncated())
    with pytest.raises(source.ScheduleUnavailable):
        source._get("/bookings", TOKEN, [], source.time.monotonic()+20)
