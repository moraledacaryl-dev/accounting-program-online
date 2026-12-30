"""Verify jointly registered reviewed Accounting integration boundaries."""
import asyncio

import httpx
from fastapi import FastAPI

from app.api import api_router
from app.api.deps import get_current_user
from app.db.database import get_db
from app.models.entities import User

PREFIX = '/api'
CHILLER = '/integrations/reception/parent-chiller-receipts'
ICE = '/integrations/reception/parent-ice-cream-receipts'
ROOMS = '/integrations/reception/booking-mirror-list'
ROOM_CHARGE = '/integrations/pos-review/room-charge'
TRANSFER = '/integrations/pos-review/transfer'
CHILLER_KEY = 'Fict-Operations-9L2uNq5zJ8vT1sD7wC0bR3xA'
ICE_KEY = 'Fict-Ice-Cream-4T7vG8pD3wM1xS6bR9nQ2yL'
POS_KEY = 'Fict-Manifest-5K3vPx2nD8wR6sB0aT7hV1jQ'


def test_reviewed_private_routes_are_jointly_registered_and_separate(monkeypatch):
    app = FastAPI()
    app.include_router(api_router, prefix=PREFIX)
    # Denial paths must never access stored financial data.
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_current_user] = lambda: User(username='fictional-unauthorized')

    # FastAPI's current included routers may be lazy _IncludedRouter nodes.
    # Inspect the actual OpenAPI projection for public contracts and the
    # registered private routes through ASGI responses below.
    schema_paths = app.openapi()['paths']
    assert PREFIX + CHILLER not in schema_paths and PREFIX + ICE not in schema_paths
    for path, method in ((ROOMS, 'get'), (ROOM_CHARGE, 'post'), (TRANSFER, 'post')):
        assert method in schema_paths[PREFIX + path]

    async def checks():
        transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 12345))
        async with httpx.AsyncClient(transport=transport, base_url='http://fictional') as client:
            for flag in ('ACCOUNTING_PARENT_CHILLER_SOURCE_ENABLED',
                         'ACCOUNTING_PARENT_ICE_CREAM_SOURCE_ENABLED'):
                monkeypatch.delenv(flag, raising=False)
            for path in (CHILLER, ICE):
                result = await client.get(PREFIX + path)
                assert result.status_code == 404
                assert result.headers['cache-control'] == 'private, no-store'
            for path in (ROOM_CHARGE, TRANSFER):
                assert (await client.post(PREFIX + path, json={})).status_code == 403

            monkeypatch.setenv('ACCOUNTING_PARENT_CHILLER_SOURCE_ENABLED', 'true')
            monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_SOURCE_ENABLED', 'true')
            monkeypatch.setenv('ACCOUNTING_PARENT_CHILLER_KEY', CHILLER_KEY)
            monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_KEY', ICE_KEY)
            monkeypatch.setenv('POS_CHILLER_MANIFEST_KEY', POS_KEY)
            monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_PROPERTY_ID', '253718')
            monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_SCOPE_SHA256', 'a' * 64)
            monkeypatch.delenv('ACCOUNTING_PARENT_ICE_CREAM_RECEIPT_SET_SHA256', raising=False)
            for path, header, wrong in ((CHILLER, 'x-parent-chiller-key', ICE_KEY),
                                        (ICE, 'x-parent-ice-cream-key', CHILLER_KEY)):
                denied = await client.get(PREFIX + path, headers={header: wrong})
                assert denied.status_code == 401, denied.text
                assert denied.headers['cache-control'] == 'private, no-store'
                forwarded = await client.get(PREFIX + path, headers={'x-real-ip': '127.0.0.1'})
                assert forwarded.status_code == 404
            # Even a correctly formatted credential reused across sibling services
            # is never accepted as either source's private identity.
            monkeypatch.setenv('ACCOUNTING_PARENT_ICE_CREAM_KEY', CHILLER_KEY)
            for path, header in ((CHILLER, 'x-parent-chiller-key'), (ICE, 'x-parent-ice-cream-key')):
                result = await client.get(PREFIX + path, headers={header: CHILLER_KEY})
                assert result.status_code == 503, result.text
                assert result.headers['cache-control'] == 'private, no-store'

    asyncio.run(checks())
