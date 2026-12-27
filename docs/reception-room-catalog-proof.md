# Protected Reception physical-room evidence (source review)

Existing owner Accounting room maps remain the only local mapping source.
The old global unit-ID map is not changed. Beds24 may reuse unit IDs across
room types; a scoped official singleton catalog can certify the pair without
asserting that a globally reused unit ID is unique. A globally reused room ID
across properties still cannot prove the existing global room-map scope.
The mirrored booking must include an exact source room ID, exact unit ID and
integer roomQty=1, and agree with the active, unique existing local Room ID.
Legacy behavior is unchanged when the flag is off. With the flag on, an expired or map-drifted previously reviewed virtual classification can only suppress a physical-unit claim; it never supplies a positive local mapping.

Provider documentation: [GET properties and includeAllRooms](https://wiki.beds24.com/index.php/OTAs%3A_How_to_connect_to_Beds24_using_API_V2) and
[API V2 pagination](https://wiki.beds24.com/index.php/Category%3AAPI_V2).
The protected verifier performs one bounded GET to the fixed official endpoint,
using the already configured Accounting access token, scoped to the existing
Reception property. It does not refresh/exchange tokens or follow redirects,
proxies, next-page links or arbitrary URLs. The response must affirm exactly
one property, property type, count=1, no further page, and each room product
must have that property ID. Duplicate or malformed property/room identifiers
fail closed. Unsupported or unknown room/dependency data is held.

One physical unit requires qty=1, exactly one valid unit ID, per-booking
allocation, unique active existing local map target, and no conflicting legacy
unit map. For any nonempty dependencies we also require an explicitly reviewed
classification for each participating physical component or virtual product.
Virtual products are not inferred from labels, blank unit names or dependency
reciprocity: a reviewed virtual product must depend on at least two reviewed
physical components and every component must have the expected reciprocal
dependency to that exact virtual product (not merely another reviewed virtual). Review the complete official
catalog/dependencies before classifying. A virtual product shows the mapped
product label, never another physical unit. Multi-unit or unclassified
dependency-bearing products cannot acquire a new physical claim from this cache.

## Release and operator-only refresh

Deploy Accounting source using its established exact-release protected gate,
with `ACCOUNTING_RECEPTION_ROOM_CATALOG_ENABLED=false` (default). No OCC
release is necessary: existing private mirror already supports the unit_name
field and verifies source property and named account scope. Do not alter
rooms, mappings, accounting bookings/folios, payment records, credentials
or other integration flags.

Use the trusted Accounting operator's existing application environment.
**No production IDs or classifications are in this repository.** The
independently reviewed property, virtual product IDs and dependent physical
component IDs are supplied only in the protected operator invocation; do not
paste them into public CI logs. Obtain separate approval for the cache-only
write and later flag activation. For example, placeholders below, not actual
property/product IDs:

```sh
cd backend
PYTHONPATH=. python scripts/verify_reception_room_catalog.py \
  --expect-property "<verified-property>" \
  --virtual-room "<reviewed-virtual-product>" \
  --dependency-physical-room "<reviewed-component-A>" \
  --dependency-physical-room "<reviewed-component-B>"
```

Repeat virtual/component flags only as needed; no classification is required
for independent products. The default dry run performs no database write.
It prints aggregate physical and virtual counts plus verification time only.
Check against the independent authoritative catalog. On exact approval run
the same command with `--expect-physical <reviewed-physical-count>
--expect-virtual <reviewed-virtual-count> --apply-cache`. Count or property
mismatch stops before cache write. The catalog and original maps are not
modified. Only one private SystemSetting evidence key is updated with
scoped identifiers, classification, map fingerprint and timestamp. There
is no schema migration or new user-facing API/permission.

After the cache is verified, approve the flag separately and inspect the
private read-only Reception result for the expected named accounts/room
scope; no real records are modified by this smoke. Positive cache proof expires after 24h,
invalidates on mapping/property/origin changes, and checks active local Room
and actual booking concordance on every read. If the provider call cannot
verify evidence, hold new assignments (the previous certificate expires in
24 hours). Arrange any periodic refresh separately via the trusted protected
operator, using the same independently reviewed classifications and exact
counts. Dependency/classification or mapping changes require a new review.
Disabling the flag restores legacy behavior without database downgrade.
