"""Direct local service transport for the protected Reception read projections."""
from fastapi import HTTPException, Request


def require_private_reception_peer(request: Request):
    """A forwarded request is not a direct same-host source, even with a key."""
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"} or any(
        request.headers.get(name, "").strip() for name in ("X-Forwarded-For", "Forwarded", "X-Real-IP")
    ):
        raise HTTPException(404, "Not found", headers={"Cache-Control": "no-store"})
