# Daily Cash Management: first staff entry pilot (default off)

This replaces no existing ledgers or records. It is a separately reviewed, narrow pilot, not approval to enable any live grant. The existing Cash Ledger, Money In/Out, Transfers, Daily Close, receipt evidence, reconciliation and owner accounting workflows remain authoritative.

## Source and entry routing

The current sheet's Master Log has Date, Account, Type, Category, Credit, Debit, Note. Its Settings defines Intake/Expense/Transfer. Historical Adjustment / Reconcile entries also exist. Some old spelling/case and type/category mismatches need owner adjudication; never infer a reclassification or import historical rows as new cash. Daily Close (Till/Drawer) has Date, Opening, Intake, Expense, Net, Expected Close, Actual Count, Variance. The sheet's last recorded physical daily closes were April 5, 2026, so they cannot seed today's count or opening.

* The physical custody labels are Café Till, Bar Till, Reception Drawer, Pool Money (confirmed separate cash box), Vault and Chiller. No assumed mapping of Pool Cafe to Pool Money or Reception Vault to Reception Drawer. Verify each exact live ID/code/type, ownership, PHP currency, daily reconciliation and physical count setting; the six labels must not share a row. PNB, Metrobank, BDO, BPI and GCash are online/bank accounts, not physical till counts.
* Café, Bar, Chiller and Room Sales remain POS / bookings-owned; no duplicate receipt in this lane. Inventory/procurement, assets, staff advance, refunds and statutory categories retain their dedicated source. Transfers must be one canonical account-to-account movement, not a separate intake and expense. Reconcile is an independent reconciliation, never a casual money adjustment.
* Eligible manual categories are only explicitly configured non-integrated cash categories: Pool Sales, Donations, Other Income, Ice Cream Sales (only if owner verifies it is not already POS-owned), Utilities, Repairs & Maintenance, Marketing, Transportation, Miscellaneous. Ice Cream Sales is a separate revenue classification, not a new cash container. Map every permitted category to an independently verified active taxonomy row, not general Cash In/Out or an inferred account. Staff select only their named account and categories.
* Pool receipt entries require today's paid adult and child counts, not prepayment amounts, independent of Security's blind gate count; count values do not derive amounts or rates, and no price is hardcoded. The separate Security/Operations count must not access Reception's pending/paid receipts. Reconcile only approved receipt quantities and amounts through a separately reviewed read-only owner adapter; this PR does not wire the adapter.
* Online payments stay with independent receipt evidence (#453 held until real receiving accounts and identities are verified); no browser bank records or owner balances exposed here. Owner must use canonical transfers and original-source refunds; no broad fallback staff link.

## Pilot UX and state

Open /daily-cash-entry through the authenticated session. Named staff enter the actual receipt/voucher number, verified assigned cash account/category, cash amount, short note and, for Pool Money, paid adult/child counts. Staff submission creates exactly one canonical pending-approval MoneyTransaction using existing model and creation service; no ledger effect or automatic journal. Every record carries the Manila business date separately from immutable server UTC capture time; client-provided timestamps are rejected. Same receipt with same actor/payload returns the original; changed/duplicate evidence requires owner review. All paths reject a stale operator header. Shared-PC UI rechecks current account on focus and visibility, and refuses handoff if logout fails.

Exact named owner reviewer sees a pending queue. Confirm only after independently typing the actual receipt, amount, and (for pool receipts) paid adult/child quantities, then entering a reason. The owner's username, ID and exact server UTC review timestamp are preserved in the canonical append-only review reason, independent of mutable updated_at. Staff see receipt capture/review time, and owners see recent review history with both actors and Manila timestamps. Approval affects existing canonical cash ledger once, not a new transaction and no automatic journal; rejection cancels the pending record. Ordinary cashflow mutations cannot bypass the independent review or erase the original. A confirmed record may be reversed through the owner's authorized canonical reversal with a reason. Separate assigned custody, verified opening, physical closing count and independent variance review are necessary before daily-close activation; current Reception summary remains an explicitly read-only ledger, not a physical count. Source-only PR does NOT activate closing or broaden receiving account access.

## Owner-confirmed role design (still requires named identity/custody verification)

Reception records only assigned Chiller, Pool Money, Reception Drawer and Vault receipts. Bartender records Bar. Café/Barista records Café and separately categorized Ice Cream Sales in the actual assigned physical till (manual only if not POS-owned). Security independently counts pool admissions in Operations and performs only the separately approved after-hours POS sales; no broad Accounting cash permission. Vault intake/expense must have the exact assigned account and source-verified category; no unrestricted withdrawal. No role is automatically enrolled or granted access. Owner settings remain the authoritative account and taxonomy editor; pilot grants require a reviewed exact account/category map.

## Configuration (fictional only, not live identifiers)

The disabled default is ACCOUNTING_DAILY_CASH_ENTRY_ENABLED=false. Only after exact named-account and custody verification may an owner-review rollout supply ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON. Example:

```json
{
  "accounts": {
    "pool_money": {
      "id": 21,
      "code": "FICT-POOL",
      "type": "cash_drawer"
    }
  },
  "categories": {
    "pool_sales": {
      "id": 31,
      "module": "other_income",
      "category": "Fictional pool admissions",
      "bucket": "Daily admissions",
      "item": "Pool cash receipts"
    }
  },
  "staff": {
    "11": {
      "username": "fictional-reception",
      "staff_id": "101",
      "department": "Reception",
      "accounts": {
        "pool_money": [
          "pool_sales"
        ]
      }
    }
  },
  "reviewers": {
    "1": "fictional-owner"
  }
}
```

Validate actual live Financial Accounts and active taxonomy under existing owner Settings before configuring. The pilot config is an exact allowlist pinned to reviewed account and category identity; changes to names/codes/categories or staff assignments fail closed instead of broadening access. A future separately reviewed owner UI can edit reviewed grants. Do not seed new financial accounts automatically. No credentials or live IDs are supplied here. Deploy web and API together only after protected checks, named-user verification and separate explicit authority. No live enrollment, grant, feature flag, posting, import, or deployment was performed.


## Combined source candidate
The independent online evidence lane is ported on top of this exact cash candidate; separate flags, named actors, account permissions and first-login routes remain intact. Cash submission and owner approval now hold any normalized receipt shared by an existing online observation, even if online evidence is disabled. The online lane already holds receipts found in the canonical cash/transfer ledger. A reference collision is not proof of a duplicate or a matching payment; leave it unresolved for independent owner investigation. No cash ledger effect occurs merely because online money is confirmed. This integration does not enable physical close or pool count reconciliation.
