# Parent pool payment aggregate

This is a default-off, server-to-server read-only projection for property 253718.
It is **finalized-day only**, not live intraday sales. The configured operating
window must end and an independent owner must certify the complete original
register, with every cash and online receipt verified and no adjustments.
The existing proof is revalidated in a repeatable read-only snapshot on every
request. A changed/reversed/partial register returns unavailable, not zero.
Manila date rollover makes prior-day proof unavailable to the current-day view.
Only Cash/GCash total centavos and adults/children leave Accounting. Neither
receipt identity, account balance, bank references nor documents leave it.
Use separately generated source credentials and owner-verified property/account/
taxonomy scope and mapping digest; never reuse the receipt-level or room key.
No flags are enabled by this change.
