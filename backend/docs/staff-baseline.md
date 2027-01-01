# Legacy Staff comparison

Source review only. Leave STAFF_BASELINE_PREFLIGHT disabled in both services and hold the revision sender. No approval, binding, replay or new credentials are implemented.

In an isolated fixture, use direct owner sessions in both apps. Supply the exact existing source_staff_id, Accounting reference_id and original individual receipt_id as positive integers in the Staff POST body at /api/v1/staff/employee-baseline/preflight. Use the returned JSON unchanged as the Accounting POST body at /api/integrations/payroll/employee-baseline/preflight. Keep these bodies private and out of logs and URLs.

Accounting compares one legacy reference and one canonical individual receipt with the submitted snapshot digest. Multiple individual receipts, missing evidence, unknown status and missing revisions need separate review. A match cannot rule out older bulk imports, source edits after export, or an owner recomputing the digest. Never use this comparison as authorization.

## Before a future write can be considered

1. Verify original receipt provenance including bulk history and identity uniqueness on both sides. Hold ambiguous IDs, conflicting statuses and changed employee codes for separate investigation.
2. For a missing revision, require a direct Staff owner to review the exact current canonical row and type CREATE REVISION with the Staff ID and reviewed digest. Under BEGIN IMMEDIATE, reread and compare the original row, status, digest and absent revision. Insert revision 1 only if still absent. Audit the actor, evidence and outcome in the same transaction. No employee edit, export or historical reconstruction.
3. Require a reviewed, authenticated live Staff read with a one-use challenge bound to the receiver reference and receipt. Establish a short source write fence for this identity through confirmation. Abort on timeout or contention. An exported hash alone cannot close this race.
4. Require a direct Accounting owner to type BIND with the reference ID, Staff ID, revision and digest. Under the employee intake lock, recheck the unchanged legacy evidence and exact fenced source snapshot. Compare and set only a NULL revision. Record immutable actor and evidence history atomically. Never update identity fields, active status, permissions or receipts.
5. Prove expiry, competing approvals, rollback and stale delivery using fictional records. Verify that the next genuine higher revision flows through ordinary authenticated intake once. Keep migration delivery held pending that proof. Never replay pending history automatically.
