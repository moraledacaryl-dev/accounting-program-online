# F04 POS cash transfer documentary custody boundary

The existing POS producer persists a stable v2 cash event UUID. Its transfer
sender maps `cash-transfer:<uuid>`, business date, source/destination Accounting
account IDs and amount to the configured route. The Accounting
`/integrations/pos-review/transfer` adapter is reference-only. Identical replay
returns the original review; changed evidence under that identity is now rejected.
This does not alter accepted transfer behavior, account permissions, live routes,
or ledger records.

A private read-only classifier recognizes exact v2 documentary evidence and
can distinguish independently verified same-day source/destination shift counts.
It never reports transfer custody complete. Shift observations have no movement
UUID, transfer-specific before/after amounts, event time, or explicit destination
receipt. Even opposite deltas equaling the transfer amount are insufficient.
Legacy transfers, invalid identities, missing account/count evidence, mixed or
ambiguous observations remain held. The classifier is not a new endpoint.

Remaining gate: a versioned, immutable transfer-specific source and recipient
observation against exact mapped cash box identity, distinct named operators,
actual event timestamps and independently reviewed before/after amounts must
be linked to the same movement UUID. Include reversals and other intervening
movements before certifying custody. No authorization or event-level linkage
currently exists in the count model; do not infer it from account/date/amount.
POS's legacy direct route defaults and explicit configured paths remain
unchanged; separately verify the deployed path is the review-only receiver.
No auto posting, ledger duplication, migrations, flags, live data or grants.
