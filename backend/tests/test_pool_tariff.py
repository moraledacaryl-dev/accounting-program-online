from datetime import date, timedelta
import json

import pytest

from app.core.business_clock import business_today
from app.models.entities import AuditEvent, FinancialAccount, MoneyTransaction, SystemSetting
from app.services import pool_tariff
from test_daily_cash_entry import ctx, PATH, h, entry

URL = PATH + '/owner/pool-tariff'
FLAG = 'ACCOUNTING_POOL_TARIFF_ENABLED'


def rates(offset=0, previous=0, adult=15000):
    return dict(effective_from=(date.fromisoformat(business_today())+timedelta(days=offset)).isoformat(),
                previous_revision=previous, adult_centavos=adult, child_centavos=10000)


def test_default_off_owner_and_explicit_date(ctx, monkeypatch):
    db, c, state, scope = ctx
    state['id'] = 1
    monkeypatch.delenv(FLAG, raising=False)
    assert c.post(URL, headers=h(1), json=rates()).status_code == 404
    assert 'pool_tariff' not in c.get(PATH+'/today', headers=h(1)).json()
    monkeypatch.setenv(FLAG, 'true')
    assert c.post(URL, headers=h(11), json=rates()).status_code == 409
    for bad in (rates(-1), rates(adult=0), rates(adult=1.5), rates(adult=True), {**rates(),'effective_from':None}):
        assert c.post(URL, headers=h(1), json=bad).status_code == 422
    state['id'] = 11
    assert c.post(URL, headers=h(11), json=rates()).status_code == 403
    assert db.query(SystemSetting).count() == 0
    state['id'] = 1
    scope['reviewers'] = {'2':'another-owner'}
    monkeypatch.setenv('ACCOUNTING_DAILY_CASH_ENTRY_SCOPE_JSON',json.dumps(scope))
    assert c.post(URL, headers=h(1), json=rates()).status_code == 403


def test_future_schedule_and_competing_owner_tabs(ctx, monkeypatch):
    db, c, state, _ = ctx
    monkeypatch.setenv(FLAG, 'true')
    state['id'] = 1
    future = rates(1,adult=15525)
    saved = c.post(URL, headers=h(1), json=future)
    assert saved.status_code == 200, saved.text
    assert c.post(URL, headers=h(1), json=future).json() == saved.json()
    assert c.post(URL, headers=h(1), json=rates()).status_code == 409
    assert db.query(AuditEvent).filter_by(entity_type='pool_tariff',user_id=1).count() == 1
    assert db.query(MoneyTransaction).count() == 0
    state['id'] = 11
    assert c.get(PATH+'/today',headers=h(11)).json()['pool_tariff'] == {'current':None}
    old = c.post(PATH+'/submit', headers=h(11), json=entry()).json()
    assert 'pool_tariff' not in old
    state['id'] = 1
    assert c.post(URL, headers=h(1), json=rates(previous=saved.json()['revision'])).status_code == 200
    assert pool_tariff.schedule(db,21,future['effective_from'])['current']['adult_centavos'] == 15525
    assert pool_tariff.schedule(db,21,business_today())['current']['adult_centavos'] == 15000
    assert 'pool_tariff' not in c.get(PATH+'/today',headers=h(1)).json()['entries'][0]


@pytest.mark.parametrize('amount,kind,status', [
    ('250.00',None,200), ('200','discount',200), ('210',None,422),
    ('260','discount',422), ('275','exception',200), ('100','refund',422),
])
def test_quantity_validation(ctx,monkeypatch,amount,kind,status):
    db,c,state,_=ctx
    monkeypatch.setenv(FLAG,'true')
    state['id']=1
    rev=c.post(URL,headers=h(1),json=rates()).json()['revision']
    state['id']=11
    body=entry(amount=amount,pool_adults=1,pool_children=1,tariff_revision=rev,tariff_exception=kind)
    assert c.post(PATH+'/submit',headers=h(11),json={**body,'pool_children':None}).status_code==422
    result=c.post(PATH+'/submit',headers=h(11),json=body)
    assert result.status_code==status,result.text
    if status==200:
        snap=result.json()['pool_tariff']
        assert snap['expected_centavos']==25000 and snap['kind']==(kind or 'standard')
    assert db.get(FinancialAccount,21).current_balance==100


def test_changed_price_replay_immutable_review_and_missing_setting(ctx,monkeypatch):
    db,c,state,_=ctx
    monkeypatch.setenv(FLAG,'true')
    state['id']=1
    rev=c.post(URL,headers=h(1),json=rates()).json()['revision']
    state['id']=11
    body=entry(tariff_revision=rev,amount='400',tariff_exception='discount',note='Original voucher checked')
    assert c.post(PATH+'/submit',headers=h(11),json=entry()).status_code==409
    first=c.post(PATH+'/submit',headers=h(11),json=body).json()
    state['id']=1
    assert c.post(URL,headers=h(1),json=rates(previous=rev,adult=16000)).status_code==200
    state['id']=11
    assert c.post(PATH+'/submit',headers=h(11),json=body).json()==first
    assert c.post(PATH+'/submit',headers=h(11),json={**body,'receipt_no':'OTHER'}).status_code==409
    assert c.post(PATH+'/submit',headers=h(11),json={**body,'tariff_exception':'exception'}).status_code==409
    state['id']=1
    proof=dict(decision='approve',receipt_no=body['receipt_no'],amount='400',reason='Checked original discount',
               pool_adults=3,pool_children=0)
    url=PATH+'/owner/'+str(first['id'])+'/review'
    assert c.post(url,headers=h(1),json={**proof,'pool_adults':2}).status_code==422
    setting=db.get(SystemSetting,rev)
    original=setting.value_json
    setting.value_json='{}'
    db.commit()
    assert c.post(url,headers=h(1),json=proof).status_code==409
    setting.value_json=original
    db.commit()
    approved=c.post(url,headers=h(1),json=proof)
    assert approved.status_code==200,approved.text
    assert approved.json()['pool_tariff']==first['pool_tariff']
    assert c.post(url,headers=h(1),json=proof).status_code==409
    assert db.get(FinancialAccount,21).current_balance==500
    assert db.query(MoneyTransaction).count()==1


def test_two_competing_writers_cannot_publish_the_same_revision(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from types import SimpleNamespace
    from fastapi import HTTPException
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.db.database import Base
    engine = create_engine('sqlite:///'+str(tmp_path/'race.db'))
    Base.metadata.create_all(engine)
    barrier = Barrier(2)
    original = pool_tariff.schedule

    def synchronized(*args):
        result = original(*args)
        barrier.wait(timeout=10)
        return result

    monkeypatch.setattr(pool_tariff, 'schedule', synchronized)

    def publish(price):
        with Session(engine) as db:
            try:
                owner = SimpleNamespace(id=1, username='fictional-owner')
                pool_tariff.save(db, 21, owner, pool_tariff.Change(**rates(adult=price)))
                return 200
            except HTTPException as exc:
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(publish, [15000, 16000])) == [200, 409]
    with Session(engine) as db:
        assert db.query(SystemSetting).count() == db.query(AuditEvent).count() == 1
        assert db.query(MoneyTransaction).count() == 0
    engine.dispose()


def test_tariff_receipt_still_needs_independent_first_entry_evidence(ctx, monkeypatch):
    from test_pool_cash_certification import fixture_window, P, ph
    import test_pool_cash_certification as cert
    _, client, state, _ = ctx
    monkeypatch.setenv(FLAG, 'true')
    state['id'] = 1
    rev = client.post(URL, headers=h(1), json=rates()).json()['revision']
    state['id'] = 11
    monkeypatch.setattr(cert, 'entry', lambda: entry(tariff_revision=rev))
    tx, proof, close = fixture_window(ctx, monkeypatch)
    day = P+'/'+proof['business_date']
    assert client.get(day, headers=ph(1)).json()['receipts'][0]['proof_valid'] is False
    assert client.post(P+'/close', headers=ph(1), json=close).status_code == 409
    path = P+'/receipt/'+str(tx.id)
    assert client.post(path, headers=ph(1), json={**proof,'children':1}).status_code == 409
    assert client.post(path, headers=ph(1), json=proof).status_code == 200
    assert client.get(day, headers=ph(1)).json()['receipts'][0]['proof_valid'] is True
