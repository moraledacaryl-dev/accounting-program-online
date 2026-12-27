# Reception's known mirrored bookings

A separate default-off read-only endpoint reuses the existing Accounting booking evidence's exact
property scope and independently validated key. Details need an explicit second opt-in
`ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED=true`. No external Beds24 calls; no financial
or booking updates. Keep route private, direct loopback, and deny forwarding and proxy requests.

Only linked successful Beds24 booking rows whose source dates overlap Manila's current day are shown;
source record timestamps, known booking status and dates are required. Cancelled/no-show/unknown
status rows are excluded. Same-day and invalid date rows are held. Returned values: source room and unit labels (room type is not proof of a unit), or corroborated local labels; guest display name, dates, booked guest count if
both source counts are known, schedule classification and individual mirror timestamp. A balance
is supplied only if the explicit source amount matches the mirrored field and the explicit
source currency is PHP. A missing balance is never calculated from prices, deposit, or payments.
No contacts, booking IDs, notes, payment references, credentials, source payloads or financial
journal data leave the source.

The result is partial, not a full manifest, actual check-in/out, or occupancy. A list of zero records
does not imply an empty property. Source heartbeat is unavailable; individual successful sync times
are not proof of up-to-date reservations. More than 100 matching source rows holds the list.

Deploy only after verifying current-day aggregate coverage, last sync times, source room versus unit
mapping and safe named identity scope. Do not display owner or other staff identities without
explicit scope. Verify production role and property with no private records printed.

When provider labels are missing, a linked local active Room is named only when the exact current room/unit mapping settings agree with the booking Room. A room-ID mapping alone does not prove the physical unit: the UI labels the unit unconfirmed. Conflicting mappings, multi-unit room IDs without a unique matching unit map, reused unit identifiers across property/room pairs, inactive or missing local links are not treated as unit assignments. A numeric unresolved source room/type or unit identifier can still be displayed if labels are absent. Never use Booking.room_name/free-text or infer vacancy. An Accounting folio balance is not substituted without separate completeness and currency evidence.
