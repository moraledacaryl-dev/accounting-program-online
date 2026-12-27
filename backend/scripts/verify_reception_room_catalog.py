"""Protected operator: certify existing room maps without modifying any booking."""
import argparse
import json
import sys

from app.db.database import SessionLocal
from app.services.reception_room_catalog import CatalogUnavailable, capture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect-property", required=True)
    parser.add_argument("--virtual-room", action="append", default=[])
    parser.add_argument("--dependency-physical-room", action="append", default=[])
    parser.add_argument("--expect-physical", type=int)
    parser.add_argument("--expect-virtual", type=int)
    parser.add_argument("--apply-cache", action="store_true")
    args = parser.parse_args()
    if args.apply_cache and (args.expect_physical is None or args.expect_virtual is None):
        parser.error("Explicit reviewed expected physical and virtual counts are required to apply cache")
    with SessionLocal() as db:
        try:
            result = capture(db, expected_property=args.expect_property,
                             virtual_rooms=args.virtual_room, dependency_physical_rooms=args.dependency_physical_room,
                             apply=args.apply_cache, expected_physical=args.expect_physical,
                             expected_virtual=args.expect_virtual)
        except CatalogUnavailable as exc:
            db.rollback()
            print(f"ROOM CATALOG HOLD | {exc}", file=sys.stderr)
            return 1
        except Exception:
            db.rollback()
            print("ROOM CATALOG HOLD | verification unavailable; no provider details logged", file=sys.stderr)
            return 1
        print(json.dumps(result, sort_keys=True))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
