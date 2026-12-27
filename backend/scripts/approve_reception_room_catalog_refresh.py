"""Trusted operator: install a once-reviewed immutable recurring refresh plan."""
import argparse
import grp
import os
import sys

from app.db.database import SessionLocal
from app.services.reception_room_catalog_refresh import prepare_plan
from app.services.reception_room_refresh_files import install_approved_plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect-property", required=True)
    parser.add_argument("--virtual-room", action="append", default=[])
    parser.add_argument("--dependency-physical-room", action="append", default=[])
    parser.add_argument("--expect-physical", required=True, type=int)
    parser.add_argument("--expect-virtual", required=True, type=int)
    parser.add_argument("--install-approved-plan", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        print("ROOM CATALOG | authorized root operator required", file=sys.stderr)
        return 1
    try:
        with SessionLocal() as db:
            plan = prepare_plan(db, expected_property=args.expect_property, virtual_rooms=args.virtual_room,
                                dependency_physical_rooms=args.dependency_physical_room,
                                expected_physical=args.expect_physical, expected_virtual=args.expect_virtual)
        if args.install_approved_plan:
            install_approved_plan(plan, group=grp.getgrnam("hiddenoasis").gr_gid)
        print(f"ROOM CATALOG | reviewed plan {'installed' if args.install_approved_plan else 'check only'}; "
              f"physical={plan['expected_physical']} virtual={plan['expected_virtual']}")
        return 0
    except Exception:
        print("ROOM CATALOG | approval unavailable; no private evidence printed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
