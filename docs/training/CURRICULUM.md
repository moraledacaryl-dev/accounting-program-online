# Accounting Training curriculum

Version 2026.12.24.1: 41 distinct source-backed lessons in 13 modules.

| Module | Lesson | Assigned roles |
| --- | --- | --- |
| A — Find your work and trust the right evidence | Find the account that actually holds the money | Cashier, Front Desk, Accounting, Manager, Auditor, Owner |
| A — Find your work and trust the right evidence | Find a saved receipt before trying again | Cashier, Front Desk, Accounting, Manager, Auditor, Owner |
| B — Money received | Record money actually received | Cashier, Front Desk, Accounting, Manager, Owner |
| B — Money received | Post the approved accounting entry with a receipt | Accounting, Manager, Owner |
| B — Money received | Correct a posted receipt with a linked reversal | Accounting, Manager, Owner |
| C — Money paid out | Record an approved payment from the correct account | Accounting, Manager, Owner |
| C — Money paid out | Stop a payment that exceeds the drawer balance | Accounting, Manager, Owner |
| C — Money paid out | Recognize a payment outside your role | Cashier, Auditor |
| D — Transfers between your accounts | Move money without creating income or expense | Accounting, Manager, Owner |
| D — Transfers between your accounts | Reverse a mistaken transfer once | Accounting, Manager, Owner |
| E — Customer balances and collections | Record a customer balance without inventing receipt | Cashier, Front Desk, Accounting, Manager, Owner |
| E — Customer balances and collections | Record a partial customer collection | Cashier, Front Desk, Accounting, Manager, Owner |
| E — Customer balances and collections | Refuse a collection above the remaining balance | Cashier, Front Desk, Accounting, Manager, Owner |
| F — Bills and supplier payments | Record a supplier bill without recording payment | Accounting, Manager, Owner |
| F — Bills and supplier payments | Pay part of an approved supplier bill | Accounting, Manager, Owner |
| F — Bills and supplier payments | Stop a supplier payment above the amount owed | Accounting, Manager, Owner |
| G — Physical counts and daily close | Record what is physically in the drawer | Cashier, Front Desk, Accounting, Manager, Owner |
| G — Physical counts and daily close | Read a closed count and preserve its evidence | Cashier, Front Desk, Accounting, Manager, Auditor, Owner |
| H — Guest folios and corrections | Add a supported charge to an open guest folio | Front Desk, Manager, Owner |
| H — Guest folios and corrections | Settle only a folio whose balance is cleared | Front Desk, Manager, Owner |
| H — Guest folios and corrections | Understand why a settled folio must be reopened | Front Desk, Manager, Auditor, Owner |
| I — Journals and the audit trail | Read a balanced trial balance without overclaiming | Accounting, Manager, Auditor, Owner |
| I — Journals and the audit trail | Post a reviewed draft journal | Accounting, Manager, Owner |
| I — Journals and the audit trail | Reverse a journal while retaining both entries | Accounting, Manager, Owner |
| J — Read financial reports correctly | Distinguish profit from cash received | Accounting, Manager, Auditor, Owner |
| J — Read financial reports correctly | Read the six business numbers (owner) | Owner |
| J — Read financial reports correctly | Read the source and cutoff of an aging report | Accounting, Manager, Auditor, Owner |
| K — Assets through their useful life | Register an asset with its useful life and salvage value | Accounting, Manager, Owner |
| K — Assets through their useful life | Stop automatic depreciation at the remaining value | Accounting, Manager, Owner |
| K — Assets through their useful life | Refuse an excessive manual depreciation amount | Accounting, Manager, Owner |
| K — Assets through their useful life | Record a supported asset disposal once | Accounting, Manager, Owner |
| K — Assets through their useful life | Recognize an asset already disposed | Accounting, Manager, Owner |
| K — Assets through their useful life | Read asset cost and depreciation history | Accounting, Manager, Auditor, Owner |
| L — Review work from connected teams | Separate a proposal from an accepted financial entry | Cashier, Accounting, Manager, Auditor, Owner |
| M — BIR books and locked periods | Read selected BIR entries and their source | Accounting, Manager, Auditor, Owner |
| M — BIR books and locked periods | Respect a locked accounting period | Accounting, Manager, Owner |
| L — Review work from connected teams | Match an already-paid owner delivery | Accounting, Owner |
| L — Review work from connected teams | Keep missing original payment evidence pending | Accounting, Owner |
| L — Review work from connected teams | Match an existing staff reimbursement without paying twice | Owner |
| L — Review work from connected teams | Link an existing supplier payable, not a duplicate bill | Owner |
| L — Review work from connected teams | Never expose owner-only receipt or reimbursement proof | Cashier |

Each role retains the source Accounting permissions. Three modes use different fictional task values. See TRAINER.md for assessment rules and coverage limits.

### December 24 source-aligned private reference review

Operational baseline a117740c207a16957168477ace41bac3981cae5b. The isolated practice uses actual Accounting Review Inbox controls: prepaid existing payment link and unmatched inspection, owner-confirmed existing staff reimbursement/payable references, and cashier-private visibility. The verifier re-reads the original evidence and checks the business ledger fingerprint unchanged. No second expense, payable or cash movement is created. Refunds and uncertain evidence require separate review; owner follow-up is not approval to pay. Real password-change permissions are preserved in copied application source; training profile and credentials remain independent. No staff, supplier or guest live records are included.

### Approved local video pre-lesson

For each owner-reviewed real-app demonstration, place the approved immutable MP4 in the isolated training data root approved-media directory and add a manifest entry keyed by exact lesson ID, {"approved":true,"file":"lesson.mp4","sha256":"<64 lowercase hex>"}. The trainer must verify footage matches the current real UI and contains only fictional data before adding the entry. Watch, learner declaration, and two server-scored questions precede practice when a valid approved clip is published. The course never claims actual attention or publishes missing clips; unapproved lessons remain guided practice for trainer review. The prelesson result is separate from source-verified practical assessment.

### Dashboard addition
Owner-only practice mirrors deployed dashboard UI at 58655d89. This is a read-only lesson. Cashier, Front Desk, Accounting Admin, Manager and Auditor roles do not gain this owner view. The existing training curriculum IDs and prior checks are unchanged.

Current source 58655d89de6f9c57765fcb916486d6e27d66a89c includes private Staff payroll review and reference-only history. The standalone trainer preserves isolation and does not permit external or legacy payment actions. Owner-dashboard and caption-only role previews are pending approval, not published.
