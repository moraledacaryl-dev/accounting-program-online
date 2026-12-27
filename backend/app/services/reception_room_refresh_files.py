"""Local protected approval and nonblocking refresh lock; no remote listener."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile

from app.services.reception_room_catalog_refresh import RefreshUnavailable, validate_plan

APPROVAL = Path("/etc/hiddenoasis-room-catalog/approved.json")
LOCK = Path("/run/accounting-room-catalog-refresh/refresh.lock")
MAX_PLAN = 64 * 1024


def _secure_directory(directory, owner, group, mode):
    try:
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or
                info.st_gid != group or stat.S_IMODE(info.st_mode) != mode):
            raise RefreshUnavailable("Protected room catalog directory is not available")
    except OSError:
        raise RefreshUnavailable("Protected room catalog directory is not available") from None


def load_approved_plan(path=APPROVAL, *, owner=0, group=None):
    # Production caller always uses fixed path, uid 0 and service primary group.
    group = os.getegid() if group is None else group
    _secure_directory(path.parent, owner, group, 0o750)
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_gid != group or
                stat.S_IMODE(info.st_mode) != 0o640 or not 0 < info.st_size <= MAX_PLAN):
            raise RefreshUnavailable("Protected room catalog approval is not available")
        with os.fdopen(fd, "rb") as handle:
            fd = None
            body = handle.read(MAX_PLAN+1)
        if len(body) > MAX_PLAN:
            raise RefreshUnavailable("Protected room catalog approval is not available")
        return validate_plan(json.loads(body))
    except (OSError, ValueError, TypeError, UnicodeError):
        raise RefreshUnavailable("Protected room catalog approval is not available") from None
    finally:
        if fd is not None:
            os.close(fd)


def install_approved_plan(plan, *, group, path=APPROVAL):
    """Privileged separate action; never automatically replace an approval."""
    if os.geteuid() != 0:
        raise RefreshUnavailable("Only the authorized root operator can install an approval")
    validate_plan(plan)
    _secure_directory(path.parent, 0, group, 0o750)
    body = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    if len(body) > MAX_PLAN:
        raise RefreshUnavailable("Protected room catalog approval is too large")
    temp = None
    try:
        # Prepare private content first, then atomically publish by exclusive
        # hard link. A preexisting path (including symlink) is never overwritten.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            os.fchown(handle.fileno(), 0, group)
            os.fchmod(handle.fileno(), 0o640)
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temp, path, follow_symlinks=False)
    except OSError:
        raise RefreshUnavailable("Approval already installed or protected directory unavailable") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


@contextmanager
def refresh_lock(path=LOCK):
    """File remains held for entire provider/cache operation; no retry loop."""
    _secure_directory(path.parent, os.geteuid(), os.getegid(), 0o700)
    fd = None
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise RefreshUnavailable("Room catalog refresh lock unavailable")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    except OSError:
        raise RefreshUnavailable("Room catalog refresh lock unavailable") from None
    finally:
        if fd is not None:
            os.close(fd)
