# Parent booked physical room proof (protected, default off)

The parent room section needs **today's booked physical rooms**, not arrivals,
departures, possession or availability. The old mirror is positive-only:
a four-day-old locally synced booking can still be confirmed upstream. A
property's complete current booked-room count cannot be inferred by omitting
stale mirror rows or subtracting from eight mapped physical rooms.

This dedicated worker reuses existing authorized Accounting Beds24 access,
not new Operations/provider credentials; the fixed-host GET transport rejects
redirects and uses bounded body, timeout, page and record limits. It does not
refresh tokens, import booking/guest/folio details, write financial records or
perform any network access from the viewer request. It stores only date,
timestamp, property, protected mapping/catalog fingerprints and physical local
room IDs in a private SystemSetting; no raw upstream data, booking IDs, prices,
guest names, credentials or amounts are persisted. Exact current valid token
is required; existing operational token maintenance remains separate.

Official contract: https://beds24.com/api/v2/apiV2.yaml (v3.0.0) specifies
arrivalTo before date, departureFrom after date, propertyId, statuses, page
and pages.nextPageExists/nextPageLink. The worker requests arrivalTo tomorrow,
departureFrom today (Manila), scopes the exact reviewed property, explicitly
fetches all six status classes, disables guests, invoice/info items and group
payload, and independently applies arrival <= day < departure. Confirmed/new
bookings only, canceled/no-show/non-booked requests/inquiries/blackouts
excluded; ambiguous allotment/waitlist/nonpayment or unmapped active
booking fails the entire proof. A confirmed/new row with an explicit negative
textual secondary statusCode also holds the entire proof because the signals
conflict; optional statusCode never creates a booking. Next-day and checkout-day-only rows never
count. Physical unit IDs are deduplicated, verified combined bookings expand
through the reviewed graph. Zero only on a complete valid upstream page set
plus complete catalog. If multiple pages, two complete reads must agree.
No exhaustive availability/occupancy assertion.

## Deployment sequence (operator guarded, do not enable during build)
1. Review and deploy this exact Accounting source and compatible Operations
   reader through existing protected procedure. Keep flag
   `ACCOUNTING_PARENT_BOOKED_ROOM_PROOF_ENABLED=false` (absent is false).
2. Verify the exact existing property, provider endpoint/authorized token
   and active approved full room catalog; no provider secrets displayed.
   Install service and timer units from reviewed release in systemd. Before
   enabling, review rate-credit impact with current integration; use dedicated
   service rather than parent web request. Systemd one-shot and private
   runtime lock, plus 5-minute persisted attempt marker, bound retries.
3. Explicitly approve activation of the new flag and timer, then run one
   protected proof refresh; verify provider response shape, full pagination,
   physical labels, independent check against current Booking calendar. Do
   not enable if provider query completeness or mapping cannot be verified.
   Confirm readonly parent API route and both existing viewer grants remain
   intact. Once active, legacy synced subset is not substituted for missing
   proof. No change to the catalog refresh or any financial sync.
4. Read-only parent route uses cached proof, last verified timestamp, 10-minute
   TTL; failed or stale evidence is unavailable, no guessed zeros. Other
   sections remain unchanged. Confirm next Manila day, a cancellation and
   correct zero only on safe fictional test. Monitor sanitized worker status.
5. Rollback: disable timer/service and new flag, return to previous release
   via protected procedure if needed. Cache is separate and never writes to
   the ledger; do not clear or alter the catalog, credentials or bookings.
