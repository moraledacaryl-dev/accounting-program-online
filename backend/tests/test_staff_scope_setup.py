"""Fictional readiness review is not a grant or account mutation."""
import json,os
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app.api import api_router,deps
from app.db.database import Base,get_db
from app.models.entities import User,Role,UserRole,UserPermissionOverride,ExternalEmployeeReference,FinancialAccount,AuditEvent,MoneyTransaction,AccountTransfer
from app.services.staff_scope_setup import ACTION
from app.services.account_setup import REUSE_ACTION
P='/api/staff-scope-setup'
@pytest.fixture
def ctx(monkeypatch):
    eng=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(eng)
    with Session(eng) as db:
        for i,name,role,pending in [(1,'Fictional Owner','owner',False),(11,'Fictional Reception','staff',True),(12,'Fictional Barista','staff',False),(13,'Fictional Guard','staff',False),(14,'Fictional Reception','staff',False),(15,'Fictional Wrong Name','staff',False)]:
            db.add(User(id=i,username='fictional-'+str(i),full_name=name,role=role,hashed_password='fixture',is_active=True,must_change_password=pending))
        db.add(User(id=16,username='audit_staff',full_name='Audit fixture',role='staff',hashed_password='fixture',is_active=True))
        for sid,code,name,dept,primary in [('101','EMP-F1','Fictional Reception','Reception','Front Desk'),('102','EMP-F2','Fictional Barista','Cafe','Kitchen'),('103','EMP-F3','Fictional Guard','Security','Security')]:
            db.add(ExternalEmployeeReference(external_source='hidden_oasis_staff_payroll',source_staff_id=sid,employee_code=code,display_name=name,department=dept,primary_department=primary,active=True))
        db.add(FinancialAccount(id=21,name='Fictional drawer',code='FICT-DRAWER',account_type='cash_drawer',currency='PHP',is_active=True,requires_physical_count=True,requires_daily_reconciliation=True,current_balance=100,opening_balance=100))
        db.add(AuditEvent(entity_type='financial_account',entity_id=21,action=REUSE_ACTION,username='fictional-owner',after_json=json.dumps({'identity_key':'reception_drawer','name':'Fictional drawer','code':'FICT-DRAWER','type':'cash_drawer'})))
        db.commit()
        state={'id':1};app=FastAPI();app.include_router(api_router,prefix='/api')
        app.dependency_overrides[get_db]=lambda:db
        app.dependency_overrides[deps.get_current_user]=lambda:db.get(User,state['id'])
        for flag in ('ACCOUNTING_DAILY_CASH_ENTRY_ENABLED','ACCOUNTING_CASH_CUSTODY_ENABLED','ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED'):
            monkeypatch.delenv(flag,raising=False)
        with TestClient(app) as c:yield db,state,c
    eng.dispose()
def h(i):return {'X-Staff-Scope-Operator':str(i)}
def payload(**changes):
    return {'local_user_id':11,'canonical_staff_id':'101','profile':'reception','account_keys':['reception_drawer','pool_money'],
        'manual_cash':True,'custody':True,'online_receipts':True,'reason':'Verified fictional canonical identity and duties','identity_verified':True,**changes}
def test_readiness_and_draft_do_not_grant_or_mutate(ctx):
    db,_,c=ctx
    data=c.get(P+'/readiness',headers=h(1));assert data.status_code==200,data.text
    assert 'password_change_required' in data.text and 'hashed_password' not in data.text and 'balance' not in data.text
    assert set(x['staff_id'] for x in data.json()['canonical'])=={'101','102'}
    assert 16 not in {x['id'] for x in data.json()['users']}
    assert data.json()['accounts']['reception_drawer']['ready'] is True
    result=c.post(P+'/review',headers=h(1),json=payload());assert result.status_code==200,result.text
    out=result.json()
    assert out['state']=='Review only — no access granted'
    assert out['reviewed_accounts']['reception_drawer']['id']==21
    assert any('Password' in x or 'password' in x for x in out['blockers'])
    assert any('Pool Money' in x for x in out['blockers'])
    assert any('Separate protected' in x for x in out['blockers'])
    assert db.query(AuditEvent).filter_by(action=ACTION).count()==1
    assert db.get(User,11).must_change_password
    assert db.query(UserRole).count()==db.query(UserPermissionOverride).count()==0
    assert db.get(FinancialAccount,21).current_balance==100
    assert db.query(MoneyTransaction).count()==db.query(AccountTransfer).count()==0
    assert not any(os.getenv(k) for k in ('ACCOUNTING_DAILY_CASH_ENTRY_ENABLED','ACCOUNTING_CASH_CUSTODY_ENABLED','ACCOUNTING_RECEPTION_PAYMENT_OBSERVATIONS_ENABLED'))
    assert c.post(P+'/review',headers=h(1),json=payload(local_user_id=14)).status_code==409
    assert c.post(P+'/review',headers=h(1),json=payload()).status_code==409
@pytest.mark.parametrize('change,status',[({'local_user_id':1},403),({'local_user_id':15},422),({'local_user_id':13,'canonical_staff_id':'103'},422),
  ({'profile':'cafe'},422),({'account_keys':['vault','bar_till']},422),({'account_keys':['pool_money']},422),
  ({'identity_verified':False},422),({'grant_access':True},422),({'manual_cash':False,'custody':False,'online_receipts':False},422)])
def test_invalid_reviews_fail_without_grant(ctx,change,status):
    db,_,c=ctx
    r=c.post(P+'/review',headers=h(1),json=payload(**change));assert r.status_code==status,r.text
    assert db.query(AuditEvent).filter_by(action=ACTION).count()==0
def test_generic_role_and_shared_pc_blocked(ctx):
    db,state,c=ctx
    db.add(Role(id=7,code='front_desk',name='Fictional broad'));db.flush()
    db.add(UserRole(user_id=11,role_id=7));db.commit()
    assert c.post(P+'/review',headers=h(1),json=payload()).status_code==403
    state['id']=11
    assert c.get(P+'/readiness',headers=h(1)).status_code==403
    assert db.query(AuditEvent).filter_by(action=ACTION).count()==0
def test_cafe_profile_cannot_request_reception_online(ctx):
    _,_,c=ctx
    p=payload(local_user_id=12,canonical_staff_id='102',profile='cafe',account_keys=['cafe_till'])
    assert c.post(P+'/review',headers=h(1),json=p).status_code==422
    r=c.post(P+'/review',headers=h(1),json={**p,'online_receipts':False})
    assert r.status_code==200,r.text


def current(c):
    response = c.get(P+'/readiness', headers=h(1))
    assert response.status_code == 200, response.text
    assert 'no-store' in response.headers['cache-control']
    return response.json()['drafts'][0]


def test_owner_rechecks_original_pair_without_replacing_history(ctx, monkeypatch):
    db, state, c = ctx
    assert c.post(P+'/review', headers=h(1), json=payload()).status_code == 200
    original = db.query(AuditEvent).filter_by(action=ACTION).one().after_json
    assert current(c)['current_identity'] == 'Password change required'
    db.get(User,11).must_change_password = False
    db.add(FinancialAccount(id=501, name='Private fixture', code='PRIVATE-DEST', account_type='bank',
                            currency='PHP', is_active=True, requires_physical_count=False))
    db.commit()
    assert current(c)['online_link'] == 'Workflow off'
    for key, value in {
        'DAILY_SCOPE_ENABLED':'true', 'CASH_ACCOUNT_ID':'21', 'CASH_ACCOUNT_CODE':'FICT-DRAWER',
        'DAILY_STAFF_USER_LINKS_JSON':'{"11":"101"}', 'DAILY_REVIEWER_IDS_JSON':'["1"]',
        'PAYMENT_OBSERVATIONS_ENABLED':'true', 'PAYMENT_DESTINATIONS_JSON':'{"501":"PRIVATE-DEST"}',
    }.items():
        monkeypatch.setenv('ACCOUNTING_RECEPTION_'+key, value)
    row = current(c)
    assert row['online_link'] == 'Named link matches'
    assert row['current_identity'] == 'Matches Accounting and imported Staff record'
    assert 'password change' in row['blockers'][0]
    assert 'PRIVATE-DEST' not in c.get(P+'/readiness',headers=h(1)).text
    for links, expected in [('{"14":"101"}','Named link missing'), ('{"11":"102"}','Staff ID differs from review'),
                            ('{"11":"101","14":"101"}','Configuration unverified')]:
        monkeypatch.setenv('ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON',links)
        assert current(c)['online_link'] == expected
    db.add(FinancialAccount(id=22, name='Other drawer', code='OTHER', account_type='cash_drawer',
                            currency='PHP', is_active=True, requires_physical_count=True, requires_daily_reconciliation=True))
    db.commit()
    monkeypatch.setenv('ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON','{"11":"101"}')
    monkeypatch.setenv('ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID','22')
    monkeypatch.setenv('ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE','OTHER')
    assert current(c)['online_link'] == 'Drawer differs from review'
    assert db.query(AuditEvent).filter_by(action=ACTION).one().after_json == original
    assert c.get(P+'/readiness', headers=h(11)).status_code == 409
    state['id'] = 11
    denied = c.get(P+'/readiness', headers=h(11))
    assert denied.status_code == 403 and 'current_identity' not in denied.text


@pytest.mark.parametrize('change,expected', [
    ('disabled','Accounting login disabled'), ('rename','Accounting login or permissions changed'),
    ('missing','Staff ID missing from import'), ('duplicate','Duplicate Staff ID in import'),
    ('inactive','Staff ID inactive in import'), ('department','Staff details changed or do not match'),
])
def test_drift_never_rematches_by_name(ctx, change, expected):
    db, _, c = ctx
    assert c.post(P+'/review', headers=h(1), json=payload()).status_code == 200
    local = db.get(User,11)
    local.must_change_password = False
    ref = db.query(ExternalEmployeeReference).filter_by(source_staff_id='101').one()
    if change == 'disabled': local.is_active = False
    if change == 'rename': local.username = 'fictional-renamed'
    if change == 'missing': db.delete(ref)
    if change == 'inactive': ref.active = False
    if change == 'department': ref.department = 'Security'
    if change == 'duplicate':
        db.add(ExternalEmployeeReference(external_source=ref.external_source,source_staff_id='101',
            employee_code='DUP',display_name=ref.display_name,department='Reception',active=True))
    db.commit()
    result = current(c)
    assert result['current_identity'] == expected
    assert result['online_link'] == 'Identity check required'


def test_owner_reception_off_and_count_policy(ctx, monkeypatch):
    db, _, c = ctx
    for key in ('BROWSER_ENABLED', 'WORKFLOW_LINKS_ENABLED', 'DAILY_SCOPE_ENABLED',
                'PAYMENT_REPORTED_DESTINATIONS_JSON'):
        monkeypatch.delenv('ACCOUNTING_RECEPTION_' + key, raising=False)
    db.get(FinancialAccount, 21).requires_physical_count = False
    db.commit()
    assert c.post(P+'/review', headers=h(1), json=payload()).status_code == 200
    result = c.get(P+'/readiness', headers=h(1)).json()
    checks = result['reception_setup']
    assert all(checks[k] == 'Off' for k in ('Browser', 'Workflow links', 'Daily scope', 'Count scope'))
    assert not result['flags_enabled']['online_receipts']
    assert checks['Pool Money'] == 'Review account identity'
    assert 'physical counts' in checks['Reception Drawer']
    assert 'count_settings_missing' not in db.query(AuditEvent).filter_by(action=ACTION).one().after_json
    assert checks['Receiving accounts'] == 'Five labelled destinations missing'
    assert current(c)['reception_checks'] == {'Access': 'Resolve identity first'}


@pytest.mark.parametrize('role', ['staff', 'parent', 'service', 'first_login'])
def test_reception_diagnostics_private(ctx, monkeypatch, role):
    db, state, c = ctx
    state['id'] = 11
    person = db.get(User, 11)
    person.role = role if role in ('staff', 'parent') else 'owner'
    person.must_change_password = role == 'first_login'
    if role == 'service':
        monkeypatch.setattr('app.services.account_setup.is_integration_username', lambda _: True)
    db.commit()
    response = c.get(P+'/readiness', headers=h(11))
    assert response.status_code == 403
    assert 'reception_setup' not in response.text and 'FICT-DRAWER' not in response.text


def test_reception_setup_exact_grants_and_drift(ctx, monkeypatch):
    db, _, c = ctx
    db.get(User, 11).must_change_password = False
    reported = {}
    for i, key in enumerate(('owner_gcash', 'dad_gcash', 'bpi', 'metrobank', 'pnb'), 30):
        kind = 'ewallet' if 'gcash' in key else 'bank'
        code = f'FICT-{i}'
        db.add(FinancialAccount(id=i, name=code, code=code, account_type=kind, currency='PHP',
                                subtype='gcash' if kind == 'ewallet' else None,
                                is_active=True, requires_physical_count=False))
        db.add(AuditEvent(entity_type='financial_account', entity_id=i, action=REUSE_ACTION,
                          username='fictional-owner', after_json=json.dumps(
                              dict(identity_key=key, name=code, code=code, type=kind))))
        reported['owner_bpi' if key == 'bpi' else key] = dict(id=i, code=code)
    db.commit()
    assert c.post(P+'/review', headers=h(1), json=payload(account_keys=['reception_drawer'])).status_code == 200
    for key, value in {
        'BROWSER_ENABLED':'true', 'BROWSER_USER_IDS':'11', 'DRAWER_SUMMARY_ENABLED':'true',
        'CASH_KEY':'Fict-DrawerKey-h2z8qC6E1xP4Nv9L3ful', 'WORKFLOW_LINKS_ENABLED':'true',
        'DAILY_SCOPE_ENABLED':'true', 'CASH_ACCOUNT_ID':'21', 'CASH_ACCOUNT_CODE':'FICT-DRAWER',
        'DAILY_STAFF_USER_LINKS_JSON':'{"11":"101"}', 'DAILY_REVIEWER_IDS_JSON':'["1"]',
        'PAYMENT_OBSERVATIONS_ENABLED':'true',
        'PAYMENT_DESTINATIONS_JSON':json.dumps({v['id']:v['code'] for v in reported.values()}),
        'PAYMENT_REPORTED_DESTINATIONS_JSON':json.dumps(reported),
    }.items():
        monkeypatch.setenv('ACCOUNTING_RECEPTION_'+key, value)
    custody = dict(accounts={'reception_drawer':dict(id=21, code='FICT-DRAWER', type='cash_drawer')},
                   staff={'11':dict(username='fictional-11', staff_id='101', department='Reception',
                                    accounts=['reception_drawer'])}, reviewers={'1':'fictional-1'})
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_ENABLED', 'true')
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_SCOPE_JSON', json.dumps(custody))
    response = c.get(P+'/readiness', headers=h(1))
    assert 'Fict-DrawerKey' not in response.text and 'balance' not in response.text
    checks = response.json()['reception_setup']
    assert checks['Browser'] == checks['Daily scope'] == 'Drawer matches'
    assert checks['Your daily review access'] == checks['Your count review access'] == 'Granted'
    assert checks['Receiving accounts'] == 'Five destinations match'
    assert current(c)['reception_checks'] == {'Browser list':'Listed', 'Daily access':'Named identity matches',
                                               'Counts':'Count assignment matches'}
    monkeypatch.delenv('ACCOUNTING_RECEPTION_PAYMENT_REPORTED_DESTINATIONS_JSON')
    monkeypatch.setenv('ACCOUNTING_RECEPTION_DAILY_REVIEWER_IDS_JSON', '["2"]')
    monkeypatch.setenv('ACCOUNTING_RECEPTION_BROWSER_USER_IDS', '12')
    custody['staff']['11']['staff_id'] = '102'
    monkeypatch.setenv('ACCOUNTING_CASH_CUSTODY_SCOPE_JSON', json.dumps(custody))
    result = c.get(P+'/readiness', headers=h(1)).json()
    assert result['drafts'][0]['online_link'] == 'Named link matches'
    assert result['reception_setup']['Receiving accounts'] == 'Five labelled destinations missing'
    assert 'missing' in result['reception_setup']['Your daily review access']
    assert result['drafts'][0]['reception_checks']['Browser list'] == 'Named login missing'
    assert result['drafts'][0]['reception_checks']['Counts'] == 'Check named count access'
    assert db.query(AuditEvent).filter_by(action=ACTION).count() == 1
