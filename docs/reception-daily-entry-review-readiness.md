# Reception direct daily transaction / independent count review readiness

**Review draft only. No route registered, no flag enabled, no deployment.**

The live read-only Reception drawer and Rooms & Guests integrations are unchanged.
Current Accounting access is broad, and live scope verification found no local
Accounting login for the three named Reception users. Do not grant the generic
`front_desk`, `cashflow.view`, `cashflow.money_in/out`, `cashflow.reconcile` or
`folios.manage` permissions merely to make the command-center links work.

## First guard, ready for fictional review

`reception_daily_scope.py` is an intentionally isolated policy building block.
It requires the existing exact active PHP drawer ID/code; daily reconciliation
and physical count settings; explicit one-to-one Accounting user-ID → canonical
Staff-ID mappings; active named Reception accounts with completed first-login
password changes; active unique canonical Reception identities from Staff; and
a distinct, exact active owner reviewer. No name or username inference is
allowed. A read-only validation function requires a durable server-attributed
count, exact drawer, canonical count actor, exact evidence revision and
explanation for any nonzero variance. It returns only validated variance to its
future trusted caller. No financial mutations, registration of a route, or
production access are in this PR.

Configuration (not set in production):
- `ACCOUNTING_RECEPTION_DAILY_SCOPE_ENABLED` default off.
- Reuse `ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID` and
  `ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE` from the current protected source.
- `ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON`: explicit one-to-one local
  user-ID strings to canonical Staff-ID strings; approved named staff only.
- `ACCOUNTING_RECEPTION_DAILY_REVIEWER_IDS_JSON`: exact distinct owner-user-ID
  strings; initial review only by an explicitly approved owner.

## Required implementation before any capture/approval

1. Verify/create canonical local Reception Accounting identities via owner
   settings, without copying passwords or granting broad permissions. Configure
   only the approved drawer, online destination/payment-method mappings and
   authorized expense scope; verify source IDs individually. A reception account
   must not read balances of owner bank, payroll or unrelated drawers.
2. Persist named work-session/custody/count evidence using immutable local
   user IDs plus canonical Staff IDs, not the generic CashReconciliation
   caller-editable `counted_by` string. Existing historical rows lacking this
   evidence cannot be accepted as independently reviewed. Decide counting
   handover when two shifts share one accounting day/drawer before enabling.
3. Create dedicated daily receipt/expense entry forms only over the canonical
   Accounting transaction service, with method/account chosen by server,
   immutable source/receipt references, status and idempotency keys. Validate
   source against existing POS/booking/folio, cashflow, receipt, refund and
   transfer records before any posting; ambiguous matches must be held and
   reviewed, not duplicate-posted. Support authorized cash expenses only,
   no owner-paid procurement duplication, no refund/transfer creation.
4. Wire immutable verification evidence and a database-lock/CAS review
   transaction around the existing Accounting reconciliation row. Server derives
   actual actor, expected ledger and variance; review is by a separate authorized
   named actor. Guard generic create/update/approve/close/reverse routes for
   the exact configured drawer so direct route calls cannot bypass the policy.
   Close only after distinct reviewer approval, matching unchanged source facts
   and recorded explanations for differences; no generic approve/close self-review.
5. Test fictional duplicates, retries, stale revisions, multiple shifts, canonical
   identity changes, ledger drift, role denial and PostgreSQL concurrency.
   Link the real forms to Operations only after protected live read-only
   qualification; enable separately with owner approval and rollback.

The existing read-only ledger summary remains available and is not an actual
physical count. No staff training or migration is distributed by this draft.
