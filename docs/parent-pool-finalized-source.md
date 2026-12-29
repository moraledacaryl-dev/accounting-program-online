# Parent Pool payment aggregate

The private GET for property 253718 retains its direct-peer check, unique aggregate secret, no-store response, consistent read-only snapshot and Manila business date. All rollout switches default off. No new accounts, ledger entries, grants, tables or credentials are needed.

## Two different kinds of evidence

With the original flags alone, only a revalidated complete register can supply totals. A changed certificate, adjustment or reversal holds the result. This remains true when intraday reporting is enabled. The source never falls back from a broken certificate to staff reports.

Before certification, optional `reported_pool_receipts` covers only recorded Pool reports. Each of `cash` and `gcash` has a submitted group and a verified subset. Each group is null when absent, or contains integer receipt_count, centavos, adults and children. Linked transactions supply evidence once. A confirmed online credit awaiting canonical linkage stays pending. Verified cash requires original receipt proof as well as independent approval. The full register still requires all three tenders, including bank transfers. Neither receipt identities nor receiving accounts leave this parent route.

Before reporting a pending online payment, Accounting checks the original submission, including the wallet and amount. Unresolved online rate exceptions hold the summary. Cash and online reports with saved rates must still match their original rate revision. Earlier receipts are never repriced using today's rates.

A transfer into or out of Pool Money on the Manila business date holds the entire intraday payment summary, including GCash. The same rule applies at close. Review the original transfer and custody evidence in the owner Pool cash review. A reversal remains visible for review and does not clear the hold. Never re-enter receipts or delete transfer history to restore totals.

Ambiguous duplicates, discrepancies, unverified mapping changes, reversals and unresolved adjustments hold the source. Resolve cash in Daily Cash and Pool cash proof, and online credits in Reception payments. The owner’s Pool register links to both proof pages by business date. Security differences and count corrections stay in Operations. A register check cannot establish admission prices or physical attendance.

## Protected release only

1. Review the existing approved exclusive source policy, named operators, actual Pool Money account and taxonomy, window, five receiving destinations and both distinct private keys. Keep the default finalized-only day digest until the new configuration has been independently reviewed.
2. To calculate the stable pin in an authorized read-only Accounting context, use `pool_complete_day.configuration_revision(pool_complete_day.complete_scope(db, reviewer, day)[3])` with the actual authorized reviewer and a Manila date. Keep this digest in protected configuration. It retains the reviewed scope, destinations, revision, window slug, times and offsets. Each certificate, report and receipt comparison still validates the exact date and window.
3. Stage both apps with the new switches off. Verify private peer and named access restrictions and compare fictional and authorized read-only evidence. Enable Operations intraday parsing first. Set `ACCOUNTING_PARENT_POOL_MAPPING_REVISION` to the reviewed stable pin together with `ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED=true` in one protected change. Check the next Manila date, pending/linked totals and invalidated-proof behavior.
4. The separate owner receipt bridge can opt into the same stable configuration digest via `ACCOUNTING_POOL_RECEIPTS_STABLE_MAPPING_ENABLED=true` and the matching Operations `RECEPTION_ACCOUNTING_POOL_MAPPING_REVISION`. This does not enable the bridge or its consumers. Retain the distinct owner key and existing named owner list.
5. On a failed check, restore the protected configuration backup, including prior day-specific pins and source switches. Disable intraday parsing in Operations last. No financial rollback is involved.
