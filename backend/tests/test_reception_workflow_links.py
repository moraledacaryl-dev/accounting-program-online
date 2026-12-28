"""One browser summary, three independent existing grants, no transaction writes."""
from test_pool_complete_day import open_day
from test_daily_cash_entry import ctx
from app.models.entities import MoneyTransaction

PATH = '/api/reception-transactions/daily-drawer-summary'
HEADERS = {'X-Reception-Operator': '11'}


def setup_links(ctx, monkeypatch):
    open_day(ctx, monkeypatch)
    for key, value in {
        'ACCOUNTING_RECEPTION_BROWSER_ENABLED': 'true',
        'ACCOUNTING_RECEPTION_BROWSER_USER_IDS': '11',
        'ACCOUNTING_RECEPTION_CASH_KEY': 'Fict-DrawerKey-h2z8qC6E1xP4Nv9L3ful',
        'ACCOUNTING_RECEPTION_DRAWER_SUMMARY_ENABLED': 'true',
    }.items():
        monkeypatch.setenv(key, value)


def test_authorized_shortcuts_are_separate_from_drawer_grant(ctx, monkeypatch):
    db, client, state, _ = ctx
    setup_links(ctx, monkeypatch)
    before = db.query(MoneyTransaction).count()
    assert 'workflows' not in client.get(PATH, headers=HEADERS).json()
    monkeypatch.setenv('ACCOUNTING_RECEPTION_WORKFLOW_LINKS_ENABLED', 'true')
    assert 'workflows' not in client.get(PATH).json()
    result = client.get(PATH, headers=HEADERS)
    assert result.status_code == 200, result.text
    assert result.json()['workflows'] == ['counts', 'cash', 'online']
    assert 'FICT' not in result.text and result.headers['cache-control'] == 'no-store'
    assert client.get(PATH, headers={'X-Reception-Operator':'12'}).status_code == 409
    state['id'] = 1
    assert client.get(PATH, headers=HEADERS).status_code == 403
    assert db.query(MoneyTransaction).count() == before


def test_unverified_lane_is_omitted_without_hiding_others(ctx, monkeypatch):
    _, client, _, _ = ctx
    setup_links(ctx, monkeypatch)
    monkeypatch.setenv('ACCOUNTING_RECEPTION_WORKFLOW_LINKS_ENABLED', 'true')
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_ENABLED', 'false')
    assert client.get(PATH, headers=HEADERS).json()['workflows'] == ['cash', 'online']
    monkeypatch.setenv('ACCOUNTING_RECEPTION_PAYMENT_REPORTED_DESTINATIONS_JSON', '{}')
    assert client.get(PATH, headers=HEADERS).json()['workflows'] == ['cash']
    monkeypatch.setenv('ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON', '{"11":"999"}')
    assert client.get(PATH, headers=HEADERS).json()['workflows'] == []
