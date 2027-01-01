"""Fictional-only negative controls for both private Pool source endpoints."""
from datetime import datetime, timezone
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.api import pool_complete_day as pool
from app.db.database import get_db

RECEIPT='Fict-PoolReceipt-M7uW8j2b6F9qCd4A'
PARENT='Fict-PoolParent-Kd69BZ5rVLq7HwAT38'
KEYS={'ACCOUNTING_POOL_RECEIPTS_KEY':RECEIPT,'ACCOUNTING_PARENT_POOL_PAYMENTS_KEY':PARENT}
DAY='2027-01-02'
PATHS={
    'receipt':('/pool-receipts/'+DAY,'X-Pool-Receipts-Key',RECEIPT,'ACCOUNTING_POOL_RECEIPTS_KEY'),
    'parent':('/parent-pool-payments','X-Parent-Pool-Payments-Key',PARENT,'ACCOUNTING_PARENT_POOL_PAYMENTS_KEY')
}

@pytest.fixture
def configured(monkeypatch):
    env={**KEYS,'ACCOUNTING_POOL_COMPLETE_DAY_ENABLED':'true','ACCOUNTING_POOL_COMPLETE_EXPORT_ENABLED':'true',
         'ACCOUNTING_PARENT_POOL_PAYMENTS_ENABLED':'true','ACCOUNTING_PARENT_POOL_PROPERTY_ID':'253718',
         'ACCOUNTING_PARENT_POOL_MAPPING_REVISION':'a'*64,'ACCOUNTING_PARENT_POOL_INTRADAY_ENABLED':'true'}
    for k,v in env.items():monkeypatch.setenv(k,v)
    calls=[]
    monkeypatch.setattr(pool.service,'now',lambda:datetime(2027,1,1,17,0,tzinfo=timezone.utc))
    monkeypatch.setattr(pool.service,'receipt_projection',lambda *_:calls.append('receipt') or {'fictional':True})
    monkeypatch.setattr(pool.service,'latest',lambda *_:None)
    monkeypatch.setattr(pool.intraday,'reports',lambda *_,**__:calls.append('parent') or {'cash':{'submitted':None,'verified':None},'gcash':{'submitted':None,'verified':None}})
    app=FastAPI();app.include_router(pool.private_router)
    eng=create_engine('sqlite://')
    def db():
        with Session(eng) as session:yield session
    app.dependency_overrides[get_db]=db
    with TestClient(app,client=('127.0.0.1',12345)) as c:yield c,calls
    eng.dispose()

@pytest.mark.parametrize('lane',['receipt','parent'])
@pytest.mark.parametrize('other',['ACCOUNTING_PARENT_CHILLER_KEY','ACCOUNTING_PARENT_ICE_CREAM_KEY','FUTURE_PARTNER_TOKEN','FUTURE_INTERNAL_PASSWORD'])
def test_key_collisions_hold_before_any_read(configured,monkeypatch,lane,other):
    c,calls=configured
    path,name,key,_setting=PATHS[lane]
    monkeypatch.setenv(other,' '+key+' ')
    r=c.get(path,headers={name:key})
    assert r.status_code==503 and not calls
    assert key not in r.text and 'no-store' in r.headers['cache-control']

@pytest.mark.parametrize('lane',['receipt','parent'])
def test_only_one_exact_header_no_forwarded_or_query(configured,lane):
    c,calls=configured
    path,name,key,_=PATHS[lane]
    assert c.get(path,headers=[(name,key),(name,'other-fictional-key')]).status_code==401
    assert c.get(path,headers=[(name,key),(name,key)]).status_code==401
    assert c.get(path,headers=[(name,key),('X-Forwarded-For',''),('X-Forwarded-For','127.0.0.1')]).status_code==404
    assert c.get(path,headers={name:key,'Forwarded':''}).status_code==404
    assert c.get(path+'?debug=1',headers={name:key}).status_code==404
    assert c.get(path).status_code==401
    assert c.get(path,headers={name:KEYS[PATHS['parent' if lane=='receipt' else 'receipt'][3]]}).status_code==401
    assert not calls
    assert c.get(path,headers={name:key}).status_code==200
    assert calls==[lane]

@pytest.mark.parametrize('key',['A'*32,'Fict-PoolReceipt- M7uW8j2b6F9qCd4A'])
def test_new_receipt_rejects_weak_or_whitespace_key(configured,monkeypatch,key):
    c,calls=configured
    monkeypatch.setenv('ACCOUNTING_POOL_RECEIPTS_KEY',key)
    assert c.get(PATHS['receipt'][0],headers={PATHS['receipt'][1]:key}).status_code==503
    assert not calls


@pytest.mark.parametrize('lane',['receipt','parent'])
@pytest.mark.parametrize('shape',['collision','duplicate','nonstr','broken','oversized'])
def test_configured_key_map_must_be_unique_valid_and_separate(configured,monkeypatch,lane,shape):
    c,calls=configured
    path,name,key,_=PATHS[lane]
    cases={'collision':'{"other":"'+key+'"}','duplicate':'{"other":"safe","other":"'+key+'"}',
           'nonstr':'{"other":7}','broken':'[','oversized':' '*32769}
    monkeypatch.setenv('INTEGRATION_API_KEYS_JSON',cases[shape])
    assert c.get(path,headers={name:key}).status_code==503
    assert calls==[]
    monkeypatch.setenv('INTEGRATION_API_KEYS_JSON','{"other":"Fict-Separate-Credential-j9wA8M3n7Q0"}')
    assert c.get(path,headers={name:key}).status_code==200
    assert calls==[lane]
