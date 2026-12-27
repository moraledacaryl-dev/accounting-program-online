# Protected recurring Reception room verification — review only

The source-only successor to #456 implements the #457 plan without changing
existing Accounting room mappings or the separate Beds24 cancellation worker.
There is **no automatic installation or activation** in the release script.
Both existing projection authorization and a new default-off recurring switch
must be true before the worker does anything.

## One-time approval (existing mappings, no staff or owner data re-entry)

Use the trusted Accounting operator's exact reviewed release and established
application environment. Existing root approval authorizes only the same
known source property, existing owner map, and explicitly reviewed physical
dependency components and virtual products. Do not log real IDs or credentials
in public CI; do not hardcode them in this repository. The original #456
catalog proof must still be fresh. If it has expired, perform the approved
source-scoped #456 verification/cache refresh first.

The trusted host admin prepares an independent group-readable, root-only
approval directory. Example only, not installed or run by this source PR:

```sh
install -d -o root -g hiddenoasis -m 0750 /etc/hiddenoasis-room-catalog
```

From the exact deployed Accounting backend, check the plan once with the
same prior authorized classifications and expected counts; no database write:

```sh
PYTHONPATH=. python scripts/approve_reception_room_catalog_refresh.py \
  --expect-property "<reviewed-property>" \
  --virtual-room "<reviewed-virtual-product>" \
  --dependency-physical-room "<reviewed-component-A>" \
  --dependency-physical-room "<reviewed-component-B>" \
  --expect-physical "<reviewed-physical-count>" \
  --expect-virtual "<reviewed-virtual-count>"
```

The root-only command uses the existing provider access token, one strict
bounded official GET and verifies current positive cache, current mapping
fingerprint, actual exact composite proof and complete normalized catalog graph.
It outputs only aggregate counts, never live identifiers. When the protected
operator has independently verified and received approval for the exact
classifications, run it with the same arguments plus `--install-approved-plan`.
It publishes a root-owned regular `approved.json` (root:hiddenoasis 0640)
atomically without replacing a previous plan. No user needs to enter new room
maps. No booking, room, folio, payment, credential, role or other integration
data is modified. A private operator-mediated replacement is required if
classifications or source mapping actually change; do not automatically
overwrite the approval.

The plan pins exact map, positive composite projection and canonical catalog
digests, classification lists, property, version and reviewed counts.
Catalog digest covers all source products' quantity, exact unit IDs,
booking allocation and validated normalized dependency graph, not names,
notes, guests, prices or credentials. Unknown dependency schemas cannot be
unattended-approved. The original #456 cache can be approved before the new
graph digest has been stored, but the fresh official check must exactly match
its existing positive composite proof.

## Runtime (explicit separate activation only)

Code deployment remains subject to Accounting's exact protected release.
Verify service account `hiddenoasis` can traverse the exact deployed runtime
and read the root-owned 0640 approval in 0750 directory without write access.
The unit uses the existing backend EnvironmentFile and fixed module, no
separate credentials. After trusted owner approval, install the two reviewed
unit files manually, verify service/timer syntax and runtime account access,
and enable only this new timer and the recurring flag. It is **not** added to
`scripts/release/activate-release.sh` and does not enable/copy the existing
cancellation reconciliation timer. Do not change the projection or financial
integration flags in this procedure.

The worker checks every two hours locally; if current identical proof is under
18 hours old it makes no provider call. When due it performs one fixed scoped
GET, verifies immutable approved map, exact positive composite and dependency
graph fingerprints, and checks active existing local targets again. Only then
commit the same private evidence with a fresh timestamp. A service-owned
non-symlink runtime lock prevents overlap; an exact compare-and-set under row
lock refuses to overwrite newer operator evidence. Provider proof is dated
at request start: even an explicitly authorized manual verification cannot
clear a confirmed hold recorded at or after that read started. The hold is
timestamped at actual confirmation under the row lock, not at worker start;
a changed hold marker also blocks the in-flight manual read even if clock
ordering is ambiguous. A fresh manual check after the hold can re-certify
through the existing approval. On transport/provider error,
no positive evidence is recorded; prior proof expires at its original 24-hour
TTL. On confirmed mapping/catalog drift, invalidate only the matching private
cache and retain suppression of formerly certified physical claims until a
separate explicit re-verification. Do not auto-recertify if source later
returns prior values. A missing cache can refresh only from the still-matching
immutable separately approved plan and exact current official proof.
No provider calls, writes or logs of private IDs occur per dashboard render.

### Release, rollback and backup coordination

The service-owned runtime lock serializes refreshes; Accounting's protected
release lock is root-private and must remain so. Before a later protected
release or rollback, or its coordinated pre-activation database backup,
record whether this timer was already authorized/enabled, stop only this
timer, wait for the one-shot service to become inactive, and then run the
existing exact-source protected workflow. Verify the resulting immutable
runtime, schema and service account; resume the timer only if it was
previously authorized and the reviewed worker/plan remain compatible.
Never broaden access to the root release lock or change the cancellation
worker. If those checks fail, leave the new timer stopped for review.
Ordinary periodic PostgreSQL transaction-consistent backups may include the
cache before or after its single-row atomic commit; that is not a financial
write or partial proof. Do not interrupt every routine backup solely for
this cache. If the actual backup method cannot certify a consistent DB
snapshot, quiesce the worker before that backup as well. No backup or release
script is changed by this source candidate.

A repeated unchanged refresh does not ask the owner again. A known conflict
requires an owner-approved re-review of the changed map or dependency graph;
do not silence that hold. Disabling the recurring switch or stopping the
dedicated timer stops recurring provider access; it does not touch cancellation
reconciliation. The existing projection remains subject to its original TTL
and all named role/property guards. No additional permissions are granted.

No production commands, unit installation, scheduling or activation were
performed in creating this source.
