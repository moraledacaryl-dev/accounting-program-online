# Protected recurring room-catalog verification: separate design review

Depends on source-only PR #456. This is documentation only, not an installed service,
enabled timer, or new provider entitlement. Keep Accounting's existing cancellation
reconciliation timer and worker completely unchanged: that workflow can alter
booking cancellation state and is outside this read-only catalog task.

## Initial and immediate protected refresh

After #456's exact approved code deployment, keep the projection OFF until an
independent official property catalog, existing owner map, current local room IDs,
explicit virtual products and explicitly reviewed physical dependencies agree.
Use the existing protected dry run and cache-only apply procedure in
`docs/reception-room-catalog-proof.md` with the independently verified exact property
and expected physical/virtual counts. The trusted release operator records the
approved normalized mapping fingerprint and the scoped catalog/composite/dependency
fingerprint privately, without source labels, names, actual IDs or token values in
public CI. Review the cache write and activation once; no repeated owner entry of
existing maps or classifications.

While the dedicated refresh worker is held, a trusted operator may perform a daily
protected check and refresh before the 24-hour expiry. Standing owner approval can
cover a repeated, unchanged check/cache refresh only; an operator must privately
compare the existing saved mapping fingerprint and the official catalog's exact
room/unit/dependency projection to the initially approved proof before applying.
Matching count alone is insufficient. The #456 operator command verifies and applies
one fresh catalog; it is not an unattended recurring job yet. If the independent
check and apply are separate, use the protected source and confirm the exact proof
did not change between them; never apply a changed classification or mapping.
No new user sign-in, classification entry or per-day approval is needed if the
owner's standing scope covers this unchanged refresh. If the source changed,
hold and ask for review; do not force the cache active.

## Proposed implementation — a dedicated default-off service, after review

* Add a separate protected worker and systemd service/timer, never the cancellation
  reconciliation worker. No automatic activation from release scripts. Runtime
  principal is the established Accounting service account; use the existing
  authorized service environment, fixed provider GET transport and no token
  refresh/rotation. Add an explicit default-off auto-refresh switch; disabling
  it stops recurring access without altering the catalog projection flag.
* Approve one immutable root-owned configuration (e.g. a JSON file readable by
  the service, not writable by it; directory and file checked for owner/mode,
  regular/no symlink, bounded bytes). Pin property, reviewed classifications,
  expected physical and virtual counts, exact owner-map fingerprint and
  normalized official catalog fingerprint. Keep all actual IDs and approvals
  off the public repository and never echo them. No privileged shell expansion,
  arbitrary command arguments or new credentials. The catalog fingerprint includes
  only relevant numeric scope, room IDs, exact quantity and unit IDs, allocation
  mode, normalized dependency/combination/assignment fields, and approved local
  targets: not names, notes, guest or billing data. Include the exact approved
  source/review version so changed schemas cannot reuse old approval implicitly.
* One-shot service runs independent of cancellation worker. Example cadence:
  inspect local cache age every two hours; only make the bounded provider GET
  when the last valid proof is at least 18 hours old or unavailable and there
  is a valid unchanged approval. Normal traffic is one call roughly every 18–20
  hours, not one per staff member or dashboard render. Skip fresh cache without
  network. Serialize operator and timer refreshes using a dedicated existing
  root-owned runtime lock/file protocol or equivalent transaction lock; no
  concurrent refresh overwrite, no auto-retry loop or provider traffic burst.
* Compare the current existing owner map to its approved fingerprint **before**
  calling the provider. Strictly validate the complete scoped response and derive
  a new proof using the approved classifications. Check exact normalized
  catalog/composite/dependency and map fingerprints, expected counts and local
  active unique targets again immediately before committing. Only atomically
  replace the private evidence timestamp/record for the identical approved
  proof. An expired certificate may refresh only when this unchanged immutable
  approval and current source independently agree; no inferred virtual product
  from labels, blank names or dependency reciprocity.
* A known mapping or source conflict must fail closed and invalidate only the
  private catalog evidence (not the owner's approval or any real accounting
  record). No automatic re-approval or auto-reclassification on count-preserving
  source changes. A network/provider failure does not create evidence; existing
  proof is usable only to its original expiry, then the private projection reverts
  to its existing conservative behavior. Log aggregate outcomes only; no
  provider body, token, dependency IDs, booking/guest names or payment data.
* Add synthetic tests for absent/disabled approval no network, fresh proof no
  network, exact repeat succeeds, stale proof with unchanged approval refreshes,
  owner-map change stops before GET, same-count changed unit/dependency graph
  holds and invalidates, concurrent refresh protection, provider timeout,
  malformed/unscoped/partial catalog, cache expiry, virtual product exclusion,
  and no writes except the private evidence row. Run exact hosted CI and
  protected deployment/rollback certification. Explicitly obtain activation
  approval for the timer and switch only after these tests and live read-only
  result verification. Revoke or disable without changing existing operations,
  financial records, staff access or the cancellation timer.

No real data, source connection, production file or scheduler is changed by
this documentation. No cadence is yet scheduled.
