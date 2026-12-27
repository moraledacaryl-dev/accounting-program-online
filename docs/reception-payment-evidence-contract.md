# Reception payment evidence — default-off backend contract (draft)

Depends on independent named-account scope PR #446; do not merge or activate this separately. The actual named Accounting Reception accounts and canonical Staff links remain unverified. **No production grant, flag, credential, receipt issuance, or financial posting is authorized.**

## Audit

- `app/api/cashflow.py` uses broad `cashflow.money_in` and `cashflow.money_out` capabilities; `MoneyTransactionCreate.status` defaults to posted. Do not grant Reception those permissions as a shortcut.
- `MoneyTransaction.reference_no`, `Record.document_ref`, `RecordSettlement.reference_no`, `EventPayment.reference_no` and `BookingFolioLine.reference_no` are existing references, not a distinct receipt number and online reference. The external transaction uniqueness and Integration Review source/event keys remain authoritative for imported events.
- `app/api/approvals.py` and Integration Review accept/post existing accounting records; neither proves that funds were actually received. `app/api/attachments.py` requires access to an existing financial entity. This draft instead reuses the shared file inspection and production malware scanner with an isolated private evidence photo (JPEG/PNG, <=2 MiB).
- Cash is deliberately held, because exact drawer custody, immutable count reconciliation and independent variance review have not been verified. No bank-credit confirmation can substitute for cash.

## Candidate workflow

1. Authorized Reception opens **Record payment**; choose Bank transfer or GCash, date and amount. Enter actual receipt number if issued, actual online reference, booking/folio reference if applicable, notes and photo when available. No generated receipt or BIR numbers; mandatory evidence photo and explicit reason when online reference is missing. Booking/folio references are staff-reported strings, not verified assignments; no lookup or new folio line.
2. The route uses the authenticated user and exact canonical Reception grant, rejects unknown or owner/admin staff actors and requires completion of first-login password change. It rejects already sourced payments (POS/Beds24/Inventory/Accounting); use the linked original workflow instead. Staff own queue is restricted to the authenticated canonical actor.
3. Durable actor/request-key unique constraint with immutable payload hash allows safe retries. Reference and photo uniqueness stop repeated same evidence; exact reference candidate detection against existing records/transfers/folio/source events and other observation records creates a discrepancy hold. It does not match by amount alone. Source systems with missing/incomplete references cannot be proven unique; always review again before financial posting. An unrelated same amount is not a match.
4. Exact owner opens **Pending Confirmation**. Filter by date, method or status; open private receipt evidence and inspect separately obtained bank/e-wallet credit. Confirm only the independently verified date, exact amount, and actual credit reference, or flag with reason. Conflicting reference stays discrepancy. If an existing unreversed posted incoming transaction has the exact verified reference, date, method and amount, use Link existing; a mere amount match is rejected. All reviewer decisions are separately retained with immutable actor, revision and reason. Repeated or stale decisions cannot overwrite terminal confirmation.
5. **Received, posting pending** is not settled, reconciled or posted. **Linked existing** is a reference to an already recorded source payment; no new transaction. This API has no ledger writer. Any later posting must reuse the audited existing owner accounting workflow and recheck cross-source duplication. Discrepancies remain available; a later independently verified owner decision is possible without overwriting the earlier decision.

## Scope/activation gates

- Separate `ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED` defaults off; also requires exact valid #446 scope, verified active unique canonical Reception identities, exact configured PHP drawer and exact owner reviewer. No generic role/permission grant or live credential change.
- UI, protected deployment certification, real named account mapping, verified source links with incomplete-reference exception review, photo retention/storage capacity and independent cash custody policy are **remaining work**. Do not represent the pending UI or cash flow as shipped.
- All API responses are private/no-store. Evidence download is scoped to the submitting canonical staff actor or exact approved owner; bytes are not included in list responses. Photos are capped per submission; before activation agree retention/volume and check backup capacity and malware scanner.
- Schema downgrade refuses deletion of observations. Keep existing records and review trail; no automated cleanup.
