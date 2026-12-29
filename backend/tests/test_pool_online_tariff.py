import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models.entities import AuditEvent, FinancialAccount, MoneyTransaction, User
from app.services import pool_online_tariff as pricing, pool_tariff as tariff
from test_pool_online_purpose import DAY, P, context, data, review, setup


def schedule(db, prior=0, adult=15000):
    return tariff.save(db, 510, db.get(User, 12), tariff.Change(
        effective_from=DAY, adult_centavos=adult, child_centavos=10000, previous_revision=prior))['revision']


@pytest.fixture
def rated(context, monkeypatch):
    db, _ = context
    app, actor = setup(context, monkeypatch)
    db.add(FinancialAccount(id=510, code='TEST-POOL', name='Fictional pool', account_type='cash_drawer',
                            currency='PHP', is_active=True, requires_daily_reconciliation=True, requires_physical_count=True))
    scope = dict(accounts={'pool_money':dict(id=510, code='TEST-POOL', type='cash_drawer')},
                 categories={'pool_sales':dict(id=441, module='other_income', category='Fictional Pool',
                                               bucket='Admissions', item='Pool Online')},
                 staff={'11':dict(username='fictional-11', staff_id='101', department='Reception',
                                  accounts={'pool_money':['pool_sales']})}, reviewers={'12':'fictional-12'})
    monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON', json.dumps(scope))
    for key in ['DAILY_CASH_ENTRY', 'POOL_TARIFF', 'ONLINE_POOL_TARIFF']:
        monkeypatch.setenv('ACCOUNTING_'+key+'_ENABLED', 'true')
    for module in [pricing, tariff]:
        monkeypatch.setattr(module, 'business_today', lambda: DAY)
    rev = schedule(db)
    with TestClient(app) as c:
        def login(uid):
            actor['id'] = uid
            c.headers['X-Payment-Operator'] = str(uid)
        login(11)
        yield db, c, login, dict(data(), amount='650.00', tariff_revision=rev)


def submit(c, body):
    response = c.post(P+'/submit', json=body)
    assert response.status_code == 200, response.text
    return P+'/owner/'+str(response.json()['id'])


def test_original_rate_replay_and_owner_only_credit(rated):
    db, c, login, body = rated
    login(13)
    assert c.get(P+'/destinations').status_code == 403
    assert c.post(P+'/submit', json=body).status_code == 403
    login(11)
    price = c.get(P+'/destinations').json()['pool_tariff']['current']
    assert price['revision'] == body['tariff_revision']
    url = submit(c, body)
    assert c.get(url).status_code == 403
    schedule(db, price['revision'], 18000)
    assert submit(c, body) == url
    for change in [dict(reported_destination_key='dad_gcash'), dict(issuer_receipt_no='ALT'), dict(online_reference='OTHER')]:
        assert c.post(P+'/submit', json={**body, **change}).status_code == 409
    login(12)
    assert c.get(url).json()['pool_tariff'] == dict(price, expected_centavos=65000, received_centavos=65000, kind='standard')
    decision = review(credit_amount=Decimal('650'))
    assert c.post(url+'/review', json=dict(decision, receiving_account_id=503)).status_code == 409
    assert c.post(url+'/review', json=dict(decision, pool_original_receipt_no='ALT')).status_code == 422
    tx = MoneyTransaction(direction='in', financial_account_id=503, amount=650, module='other_income',
        category='Fictional Pool', subcategory='Admissions', level3_item='Pool Online', transaction_date=DAY,
        payment_method='gcash', reference_no='G-TEST-01', status='posted', posted_at=DAY)
    db.add(tx)
    db.commit()
    link = dict(decision, action='link_existing', existing_transaction_id=tx.id)
    assert c.post(url+'/review', json=link).status_code == 409
    tx.financial_account_id = 501
    db.commit()
    linked = c.post(url+'/review', json=link)
    assert linked.status_code == 200, linked.text
    assert c.get(url).json()['pool_evidence_status'] == 'verified_linked'
    report = P+'/owner/pool-report/'+DAY
    assert c.get(report).json()['methods']['gcash']['verified_centavos'] == 65000
    tx.is_reversed = True
    db.commit()
    assert c.get(url).json()['pool_evidence_status'] == 'held'
    assert c.get(report).json()['methods']['gcash']['verified_centavos'] is None
    assert db.scalars(select(MoneyTransaction)).all() == [tx]


@pytest.mark.parametrize('actual,kind', [('400','discount'), ('300','exception'), ('700','exception')])
def test_unallocated_difference_is_held(rated, actual, kind):
    db, c, login, body = rated
    body['amount'] = actual
    assert c.post(P+'/submit', json=body).status_code == 422
    body['tariff_exception'] = kind
    assert c.post(P+'/submit', json=dict(body, note=None)).status_code == 422
    url = submit(c, body)
    login(12)
    detail = c.get(url).json()
    assert detail['status'] == 'discrepancy' and 'allocation' in detail['pool_price_hold']
    assert c.post(url+'/review', json=review(credit_amount=Decimal(actual))).status_code == 409
    flagged = c.post(url+'/review', json=dict(action='flag', expected_revision=1, reason='Check allocation'))
    assert flagged.status_code == 200, flagged.text
    assert c.get(url).json()['pool_tariff']['received_centavos'] == int(actual)*100
    assert not db.scalar(select(MoneyTransaction))


def test_missing_evidence_cannot_be_repriced(rated):
    db, c, login, body = rated
    url = submit(c, body)
    event = db.scalar(select(AuditEvent).filter_by(entity_type=pricing.ENTITY))
    event.after_json = '{}'
    db.commit()
    assert c.post(P+'/submit', json=body).status_code == 409
    login(12)
    assert c.get(url).json()['pool_price_hold'] == pricing.HOLD
    assert c.post(url+'/review', json=review(credit_amount=Decimal('650'))).status_code == 409


def test_old_service_day_never_uses_current_rate(rated, monkeypatch):
    _, c, login, body = rated
    monkeypatch.setattr(pricing, 'business_today', lambda: '2026-12-27')
    assert c.post(P+'/submit', json=body).status_code == 409
    url = submit(c, dict(body, tariff_revision=None))
    login(12)
    assert 'pool_tariff' not in c.get(url).json()


def test_unavailable_pool_mapping_does_not_block_other_receipts(rated, monkeypatch):
    _, c, login, body = rated
    monkeypatch.delenv('ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON')
    assert c.get(P+'/destinations').json()['pool_tariff'] == {'unavailable':True}
    assert c.post(P+'/submit', json=body).status_code == 503
    url = submit(c, dict(body, payment_purpose='other', pool_adults=None, pool_children=None,
                         pool_service_date=None, tariff_revision=None))
    login(12)
    assert 'pool_tariff' not in c.get(url).json()
