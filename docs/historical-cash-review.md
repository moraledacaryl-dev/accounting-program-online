# Historical Cash Review (owner only)

This evidence-only workspace stages rows from a reviewed private historical spreadsheet. It does not create MoneyTransactions, account transfers, tax records, journals, opening balances, physical counts, or financial approvals. It accepts no financial account IDs or posting flags. Source dates and account descriptions are retained as reported, not inferred.

From Account identity setup, choose Historical cash review, paste the selected 13-column A:M staging data rows, preview, then Stage evidence only. The 100-row requests are atomic; the screen can stage larger ranges in chunks. Retrying identical immutable references is idempotent, including decimal precision normalization. Conflicting references fail without saving that batch. Repeated imports of differently named sources are not claimed to be the same economic event, so duplicate-candidate and overlap hold reasons must remain visible. Only one review per source is stored; review status is evidence checked, held, or excluded duplicate/noncash. No status authorizes posting.

Prior to any separate future actual ledger workflow, verify the exact effective date, custody account and counterpart (including legacy identities), actual tender, independent receipt/folio/bank evidence, duplicate risk, tax-period lock and existing ledger/GL records. Do not post noncash discounts or remittances as expenses; a two-sided transfer is one movement, never two expenses. No synthetic starting balance. This workspace deliberately does not perform those postings.

The existing account and cash lane activation permissions remain unchanged. The protected deployment checklist must verify migration, owner-only server access, stale operator protection, and no ledger changes.
