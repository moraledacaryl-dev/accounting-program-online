"""One-shot catalog evidence-only refresh; never invoked by the cancellation worker."""
import os
import sys

from app.db.database import SessionLocal
from app.services.reception_room_catalog import enabled
from app.services.reception_room_catalog_refresh import refresh_due
from app.services.reception_room_refresh_files import load_approved_plan, refresh_lock


def main():
    if os.getenv("ACCOUNTING_RECEPTION_ROOM_CATALOG_AUTO_REFRESH_ENABLED") != "true" or not enabled():
        print("ROOM CATALOG | disabled")
        return 0
    try:
        with refresh_lock() as acquired:
            if not acquired:
                print("ROOM CATALOG | busy")
                return 0
            plan = load_approved_plan()
            with SessionLocal() as db:
                result = refresh_due(db, plan)
                print("ROOM CATALOG | " + result)
                return 0 if result in {"refreshed", "fresh_skip", "disabled", "superseded"} else 1
    except Exception:
        # Do not log traceback, provider response, database URL or private plan.
        print("ROOM CATALOG | unavailable; no positive evidence recorded", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
