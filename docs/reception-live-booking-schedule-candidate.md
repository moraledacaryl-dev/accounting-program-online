# Direct Beds24 V2 Reception schedule candidate (not live)

This isolated default-off addition uses official API v2 documentation at
https://beds24.com/api/v2/apiV2.yaml and https://wiki.beds24.com/index.php/API_V2.0.
It avoids the existing Accounting sync because that can write mirrors, folios,
guest maps and receivables and refresh a persisted token. No live source calls,
credentials, source access or booking records were used in its development.

## Contract

`GET /api/integrations/reception/booking-schedule` requires a distinct high-entropy
server-only `ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY` in
`X-Reception-Schedule-Key`, a dedicated explicit property ID
`ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_ID`, and a short-lived **access
token** `ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN` held only on the
server. No refresh or token persistence. The separate flag
`ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_ENABLED=true`, property timezone
`ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE=Asia/Manila`, and
`ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE_VERIFIED=true` are
required. The owner must verify the exact Beds24 property timezone in the source
control panel first: the official property GET schema has no timezone field.
This explicit timezone setting is an attestation, not remotely verified.

The candidate calls fixed `https://beds24.com/api/v2/authentication/details` before
any booking read; valid token, precisely `read:bookings` scope, numeric matching
`onlyPropertyId`, no linked-property scope and adequate remaining token validity
are mandatory. It then calls documented `GET /bookings?filter=current` with
exact property and explicit all documented statuses. Official filter semantics
are arrival <= property today <= departure. All dates are treated as that
property's Manila calendar day. No invoice, info or guest detail expansions.
Only sanitized group identity, room, dates, and status facts are transiently
retained; no guest PII, charges, raw responses, token or identifiers are
returned, logged, or persisted. The upstream base response may contain fields we
don't need; these are deliberately neither projected nor recorded.

The server-only response includes the numeric configured property scope ID for the
Operations receiver to pin independently and strip before sending to staff.
It contains no booking or guest identifier. The remaining response is count-only
scheduled groups:
- scheduled arrival groups (arrival today);
- scheduled checkout groups (departure today);
- scheduled overnight groups (arrival <= today < departure).
Confirmed/new bookings are counted; request, inquiry, black, cancellation and
explicit no-show/cancellation substatuses are excluded. Ambiguous active
substatuses (allotment, waitlist, non-payment) are held until their source
semantics are verified in staging. Group master identities deduplicate combined
rooms; group members with different dates count once per applicable metric.
None of these dates establish actual check-in, actual checkout, physical room
vacancy, or confirmed number of guests. Actual metrics remain null; no source
balance/financial total.

Every page needs success, booking type, valid paging metadata, count consistent
as either per-page or total, unique IDs and valid property/date/status/group
facts. The next page pointer is checked but never followed; the next request is
reconstructed to the fixed validated host. A 12-page/1,200-row/1-MiB-per-response
cap and 25-second read budget apply; 429/offline/invalid/partial/future-day
cross-over returns generic unavailable, never zero. A second complete sanitized
read must match on multi-page results. V2 has no documented atomic snapshot
token, so this is a bounded validated full schedule read, not an immutable
reservation snapshot; changed schedules can become stale immediately.

## Release holds

Do not enable or call from Operations until staging verifies the exact property
timezone, property-only token scopes/expiry, the actual V2 `count` and
`nextPageLink` formats, group metadata/zero-group conventions, status filters,
and cancellations/moves with fictional data. Verify no unexpected data retained
in logs/error traces. The actual physical arrival/departure source must remain
separate. Keep independent service ingress restricted and add throttling or a
reviewed bounded scheduled read strategy before using from a staff dashboard;
the candidate intentionally does not cache or persist. Multi-page consistency
checks consume extra API credits. The inbound schedule key and upstream token must be distinct from every other Reception source and Accounting integration/application credential; a collision with the cash or mirror-evidence key also disables that corresponding read view. No actual credentials should be copied to
code, logs, environment drafts, or browser. A production token must be
provisioned through an approved secret path and renewed safely; no existing
broad Accounting credential reuse. This is not enabled, merged or deployed.
