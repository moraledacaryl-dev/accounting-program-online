# Accounting training: current-work readiness reference (owner review)

This is a source-only addition to the existing standalone Accounting Training course 2026.12.24.1, based on the separately deployed Accounting release `73fdeac5183800594ef375a918af65d566141c0d` and the owner's 29 December 2026 live review. It is not a rebuilt package, a production feature activation, a graded exercise, or a new course version.

## Before distributing
- The guide is shown on the existing Training home after enrolment, using the enrolled fictional training role. Front Desk sees only the staff checklist and pool visitor distinction; cashier sees staff readiness; Accounting/manager/auditor see finance evidence and independent review principles. Owner sees verified setup and evidence-only actions. Unknown roles have no guide.
- Named staff cash lanes were Off at the owner's review. Verify actual permissions, assigned cash box/opening and receiving account before using updated staff lanes. No active cash, pool or breakfast procedure or capability is implied by these notes.
- Staying guests have complimentary pool access; outside day visitors are charged. Security's count and Reception's payment records remain separate.
- Existing production code is unmodified. Practice remains an older isolated fictional simulator; the new guide makes this distinction explicit. Existing IDs, course version, grades, assessments, approved media, and source contract must stay unchanged.
- Verify the exact built source and browser tests before distributing a new platform package. Do not merge into main: this draft targets the standalone training branch only.

## Actual live source reviewed
- `frontend/app/staff-scope-setup/page.js`: review identity and assigned duties, without granting access.
- `frontend/app/account-setup/page.js`: verified existing identity vs separate inactive draft or historical hold.
- `frontend/app/historical-cash-review/page.js` and `docs/historical-cash-review.md`: stage evidence only; review decisions not posted.
- `frontend/app/cash-custody/page.js`, `frontend/components/cashflow/PHPDenominationInputs.js`: physical count total or pieces and separate independent review.
- `frontend/app/reception-transactions/page.js`, `docs/reception-cash-integration.md`: read-only scope and expected ledger cash not equivalent to physical count.
- The Front Desk distinction between staying guests and day visitors follows the owner's explicit correction; no price or unverified source mapping is taught.

## Newer merged Accounting source (not a live deployment claim)
- [Accounting #544](https://github.com/moraledacaryl-dev/accounting-program-online/pull/544) separates count submission from independent review and close. The newer `frontend/components/cashflow/DailyCashForm.js` removes Reviewed/Closed as count-entry options; a different authorized named user uses Approvals. `backend/app/services/cashflow_service.py` and `backend/app/services/reconciliation_atomicity_service.py` retain the independent review and invalidate previous review on count replacement. This reference guide teaches the distinction conditionally, after release and named access verification. The isolated simulator, graded lessons, approved media and recorded historical review date are unchanged. Do not certify the older simulator as reproducing the newer production behavior.

## Newer complete-day Pool receipt evidence (source reviewed, activation not implied)
- Accounting #546 requires original verified evidence for a non-Pool Other exclusion. #547 holds complete-day proof when an explicitly linked correction is found on a later business date, and does not hold merely for unrelated transactions in the same account. The owner-only readiness reference teaches this conditional workflow: retain source evidence, do not treat missing proof as zero, do not infer refund quantity or create an adjustment to clear a hold. The isolated practice simulator and graded exercises have not been re-certified for this newer integration. Do not activate or distribute training based on this guide.

## Test instructions
Run the existing standalone native training launcher from an isolated, marked local training directory, not the production service. Verify the reviewed-source contract before packaging. The new `frontend/tests/training/readiness-reference.spec.js` is collected by `frontend/playwright.training.config.js` and exercises the real `/training` route on desktop and tablet. Run it against the native launcher:
```
cd frontend
npx playwright test --config playwright.training.config.js tests/training/readiness-reference.spec.js
```
For local static data regression, run `node --test frontend/tests/training-readiness.test.mjs` from repo root. Retain the existing complete platform build/acceptance gates. This guide introduces no API call, production link, financial action, lesson completion or training credential.
