"""Restricted automatic booked-room proof; no live financial sync."""
import fcntl
import os
import sys

from app.db.database import SessionLocal
from app.services.parent_booked_room_proof import enabled, refresh_due


def main():
    if not enabled():
        print("BOOKED ROOM PROOF | disabled")
        return 0
    try:
        path = "/run/accounting-parent-booked-rooms/refresh.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("BOOKED ROOM PROOF | busy")
                return 0
            with SessionLocal() as db:
                result = refresh_due(db)
                print("BOOKED ROOM PROOF | " + result)
                return 0 if result in {"refreshed", "fresh_skip", "disabled", "superseded"} else 1
        finally:
            os.close(fd)
    except Exception:
        print("BOOKED ROOM PROOF | unavailable; no new positive evidence", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
