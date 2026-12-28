from decimal import Decimal
import pytest
from pydantic import ValidationError
from types import SimpleNamespace
from app.schemas.cashflow import CashReconciliationCreate


def make(**kw):
    return CashReconciliationCreate(**{'financial_account_id':1,'reconciliation_date':'2026-12-28','actual_counted':40.27,**kw})


def test_denomination_lines_server_computed_and_manual_unchanged():
    count=make(denomination_counts={'bill_20':1,'coin_20':1,'coin_025':1,'coin_001':2},counted_by='forged')
    assert count.counted_by is None
    assert [(x.amount,x.notes) for x in count.lines]==[(20,'Pieces: 1'),(20,'Pieces: 1'),(.25,'Pieces: 1'),(.02,'Pieces: 2')]
    count.validate_denomination_account(SimpleNamespace(is_active=True,requires_physical_count=True,account_type='cash_drawer',currency='PHP'))
    for account in [SimpleNamespace(is_active=True,requires_physical_count=True,account_type='bank',currency='PHP'),SimpleNamespace(is_active=False,requires_physical_count=True,account_type='safe',currency='PHP')]:
        with pytest.raises(ValueError):count.validate_denomination_account(account)
    assert not make(actual_counted=49.25).lines
    assert make(actual_counted=0,denomination_counts={'bill_20':0}).lines[0].amount==0


@pytest.mark.parametrize('changes',[
    {'denomination_counts':{'bill_20':1}},
    {'denomination_counts':{'bill_20':True}},
    {'denomination_counts':{'bill_20':-1}},
    {'denomination_counts':{'bill_20':'1'}},
    {'denomination_counts':{'bill_20':1.1}},
    {'denomination_counts':{'bill_20':1000000}},
    {'denomination_counts':{}},
    {'denomination_counts':{'unknown':1}},
    {'lines':[{'line_label':'PHP denomination: 20 bill','amount':40.27}]},
])
def test_denominations_reject_manipulated_payload(changes):
    with pytest.raises(ValidationError): make(**changes)


def test_additive_migration_retains_populated_original_custody(tmp_path):
    import os, subprocess, sys, sqlite3
    from pathlib import Path
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.models.entities import User, FinancialAccount
    path=tmp_path/'cash-denominations.db'
    url='sqlite:///'+str(path)
    env={**os.environ,'DATABASE_URL':url}
    def migrate(rev):
        subprocess.run([sys.executable,'-m','alembic','upgrade',rev],cwd=Path(__file__).resolve().parents[1],env=env,check=True,capture_output=True)
    migrate('0027_pool_complete_day_evidence')
    engine=create_engine(url)
    with Session(engine) as db:
        db.add(User(id=9001,username='migration-fixture',full_name='Fictional counter',role='staff',is_active=True,hashed_password='fixture'))
        db.add(FinancialAccount(id=9001,name='Migration Fixture Cash',code='DENOM-FICT',account_type='cash_drawer',currency='PHP',is_active=True,requires_physical_count=True,current_balance=100,opening_balance=100))
        db.commit()
    engine.dispose()
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO cash_custody_observations(id,account_id,account_key,account_code,active_account_id,actor_id,actor_username,staff_id,request_key,business_date,opening_amount,opened_at,opening_note) VALUES(1,9001,'pool_money','DENOM-FICT',9001,9001,'migration-fixture','FICT','request','2026-12-28',100.27,'2026-12-28T01:00:00Z','Actual previous count')")
        before=c.execute('SELECT id,opening_amount,opening_note,active_account_id FROM cash_custody_observations').fetchall()
    migrate('head')
    with sqlite3.connect(path) as c:
        assert before==c.execute('SELECT id,opening_amount,opening_note,active_account_id FROM cash_custody_observations').fetchall()
        assert c.execute('SELECT opening_denominations,closing_denominations FROM cash_custody_observations').fetchall()==[(None,None)]
        assert c.execute('SELECT version_num FROM alembic_version').fetchone()[0]=='0029_cash_denominations'


def test_owner_count_lines_saved_and_closed_count_does_not_change_ledger():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.db.database import Base
    from app.models.entities import FinancialAccount, CashReconciliationLine, CashReconciliation, MoneyTransaction, AccountTransfer
    from app.services.reconciliation_atomicity_service import create_cash_reconciliation_uncommitted
    from app.services.cashflow_service import close_cash_reconciliation, update_cash_reconciliation
    from app.schemas.cashflow import CashflowActionPayload
    engine=create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(FinancialAccount(id=9001,name='Fictional Cash',code='DENOM-TEST',account_type='cash_drawer',currency='PHP',is_active=True,requires_physical_count=True,opening_balance=40.27,current_balance=40.27))
        db.commit()
        count=make(financial_account_id=9001,denomination_counts={'bill_20':2,'coin_025':1,'coin_001':2},counted_by='forged')
        item=create_cash_reconciliation_uncommitted(db,count,username='fictional-counter')
        db.commit()
        assert item['counted_by']=='fictional-counter'
        assert item['actual_counted']==40.27
        assert [line['notes'] for line in item['lines']]==['Pieces: 2','Pieces: 1','Pieces: 2']
        assert db.query(CashReconciliation).count()==1 and db.query(CashReconciliationLine).count()==3
        close_cash_reconciliation(db,item['id'],CashflowActionPayload(reason='Fictional verified count'),username='fictional-owner')
        with pytest.raises(ValueError,match='Closed reconciliation'):
            update_cash_reconciliation(db,item['id'],make(financial_account_id=9001,denomination_counts={'bill_20':2,'coin_025':1,'coin_001':2}),username='fictional-counter')
        db.rollback()
        assert db.query(CashReconciliationLine).count()==3
        assert db.query(MoneyTransaction).count()==db.query(AccountTransfer).count()==0
        assert db.get(FinancialAccount,9001).current_balance==Decimal("40.27")
    engine.dispose()
