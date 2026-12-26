# Reception booking source evidence (default-off candidate)

This endpoint is **not** a daily booking manifest, guest count, balance, or Beds24
heartbeat. Existing Accounting booking maps may be partial: webhooks and single
booking fetches cover selected IDs, the recent sync has a bounded result limit,
and historical arrival-date backfill may fail or be rate-limited. Unchanged room
events are suppressed by the outbox, while an error can update a map's
`last_synced_at`. No absence of reports means no arrivals/departures.

`GET /api/integrations/reception/booking-source-evidence` returns only aggregate
timestamps of an existing, still-linked successful booking mirror and a known
property-mapped error attempt; the timestamps are optional. The response also
contains read time, a fixed partial coverage marker, no source heartbeat, and
`complete_manifest_verified: false`. The endpoint is never a claim of current
availability, actual departure, operational room vacancy, or financial data.
No guest or booking identifiers, upstream raw data, contacts, error descriptions,
credentials, prices, payments or folios are returned. It does not call Beds24 or
mutate any record.

Off by default, requiring a distinct high-entropy server-only
`ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY` (sent in
`X-Reception-Booking-Key`), verified exact numeric property scope
`ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID`, and explicit
`ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_ENABLED=true`. The booking-evidence key must be distinct from the Reception cash and schedule keys, dedicated Beds24 schedule token and other Accounting integration/application credentials; credential collisions hold the corresponding views. Never forward the key or
endpoint directly to a staff browser. Operations must independently authorize
the signed-in person and restrict network ingress before integration. Keep
disabled until the owner reviews scope, property configuration, and staging.

Future complete daily schedule requirements:
- Canonical property, all linked room/inventory assignments, service date in Manila,
  and the read/bookings-only Beds24 credential provisioned and verified.
- Verify exact API v2 filters for arrivals, departures and overlapping stays,
  property scope and status/substatus (including cancelled/no-show and unknown).
  Confirm every page using official paging metadata; duplicate/conflicting IDs,
  partial or failed pages, expired timestamps, and rate limit failures are held.
- Do not claim source-health from a local event or a successful response from an
  unrelated property/booking. Only a verified complete read establishes a
  snapshot's coverage and date. Never overwrite actual check-in/out or
  housekeeping vacancy from a reservation date. Group/combined-room bookings
  and moved bookings need explicit handling.
- Do not infer the number of guests or balance from the number of bookings,
  missing guest counts, or stale mirror fields. Financial totals require a
  separate verified authorization and source semantics.
- Update training only after actual role, protected integration and browser checks.
- No two-way Beds24 writes, token exposure, or real-record test mutation.

Reference: https://wiki.beds24.com/index.php/API_V2.0 (pagination and read scope),
https://beds24.com/api/v2/ (verify current endpoint filters).

For same-host production Reception, source routes require direct loopback
requests and reject forwarded traffic even if a key is present. Use the exact
private loopback source; do not expose these paths through the public proxy.
Historical Accounting mirror UTC timestamps with a space separator are
normalized before ordering, so the newest valid same-day mirror is retained.
