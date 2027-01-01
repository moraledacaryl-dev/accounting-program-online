#!/usr/bin/env python3
"""Opt-in fictional POS -> Inventory -> Accounting COGS acceptance.

Use disposable sibling checkouts: accounting-program-online, pos-cloud-online,
inventory-procurement, each backend/.venv installed from the repo's test lock.
Run from the Accounting backend with --accounting-sha set to the exact reviewed
candidate commit. The program refuses altered tracked trees and .env files.
It starts only ephemeral loopback servers, uses separate temporary SQLite DBs,
and never reads real business records or calls a production endpoint.
"""
import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PINS = {
    'pos-cloud-online': '6fde7240faab23c07cd291960fa5236ab91b8de8',
    'inventory-procurement': 'd054b9447ca3081de1cced42a8bb07a151536738',
}


def require(value, message):
    if not value:
        raise AssertionError(message)


def child_env(repo, temp, key, pos_token, inventory_url, accounting_url):
    base = ROOT / repo / 'backend'
    require(not (base / '.env').exists() and not (base.parent / '.env').exists(), 'refuse checkout containing .env')
    return {'PATH': os.environ['PATH'], 'HOME': str(temp), 'PYTHONPATH': str(base) + os.pathsep + str(base / 'tests'),
            'DATABASE_URL': 'sqlite:///' + str(temp.resolve() / (repo + '.sqlite')), 'SECRET_KEY': secrets.token_hex(32),
            'JWT_SECRET': secrets.token_hex(32), 'POS_INTEGRATION_TOKEN': pos_token,
            'INTEGRATION_API_KEY': key, 'INVENTORY_INTEGRATION_TOKEN': pos_token, 'INVENTORY_INTEGRATION_ENABLED': 'true',
            'INVENTORY_API_BASE': inventory_url + '/api/v1', 'ACCOUNTING_API_BASE': accounting_url + '/api',
            'ALLOW_DEFAULT_ADMIN_BOOTSTRAP': 'false', 'RATE_LIMIT_ENABLED': 'false',
            'UPLOADS_DIR': str(temp / 'uploads'), 'RECIPE_REFERENCE_DIR': str(base / 'tests' / 'fixtures' / 'recipe-reference-assets'),
            'CHAIN_TMP': str(temp), 'CHAIN_INVENTORY_URL': inventory_url, 'CHAIN_ACCOUNTING_URL': accounting_url,
            'CHAIN_MODE': 'isolated-fictional-test'}


def tempdir():
    require(os.environ.get('CHAIN_MODE') == 'isolated-fictional-test', 'refuse direct child invocation')
    path = Path(os.environ['CHAIN_TMP']).resolve()
    require(path.is_dir() and path.parent == Path('/tmp').resolve() and path.name.startswith('oasis-fictional-cogs-'), 'only disposable /tmp database paths')
    require(os.environ['DATABASE_URL'].startswith('sqlite:///' + str(path) + '/'), 'not a disposable DB')
    for name in ('CHAIN_INVENTORY_URL', 'CHAIN_ACCOUNTING_URL'):
        require(os.environ[name].startswith('http://127.0.0.1:'), 'not a loopback URL')
    return path


def dump(name, value):
    (tempdir() / name).write_text(json.dumps(value, default=str))


def read(name):
    return json.loads((tempdir() / name).read_text())


def inventory_server(port):
    tempdir()
    import uvicorn
    from fastapi.testclient import TestClient
    from app.db.base import Base
    from app.db.session import SessionLocal, engine
    from app.main import app
    from app.models.user import User
    from app.core.security import hash_password
    from app.services.classification_defaults import ensure_operating_structure_defaults
    from test_pos_sync import auth_headers, seed_mapping
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        ensure_operating_structure_defaults(db)
        db.add(User(email='owner@example.com', full_name='Fictional Owner', password_hash=hash_password('password123'), role='owner'))
        db.commit()
    with TestClient(app) as client:
        loc, ing, recipe, mapping = seed_mapping(client, auth_headers(client))
    dump('inventory_seed.json', {'location': loc['id'], 'ingredient': ing['id'], 'recipe': recipe['id'], 'mapping': mapping['id']})
    uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning', lifespan='off')


def accounting_server(port):
    tempdir()
    import uvicorn
    from fastapi import FastAPI
    from app.db.database import Base, engine, SessionLocal
    from app.api.integration_review import router
    from test_inventory_pos_cogs_integration import seed_cogs_mapping
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_cogs_mapping(db)
    app = FastAPI()
    app.include_router(router, prefix='/api/integration-review')
    uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning', lifespan='off')


def pos_stage():
    tempdir()
    from pytest import MonkeyPatch
    from sqlalchemy.orm import Session
    from app.models.entities import CatalogItem, SyncOutboxEvent
    from app.api import orders
    from app.services import inventory_integration as integration
    from test_category_settlement_evidence import source
    from test_inventory_reversal_evidence import checkout, explicit_refund, by_kind, deliver
    with MonkeyPatch.context() as mp:
        mp.setattr(orders, 'publish_refund_kds_refresh', lambda *args, **kwargs: None)
        fixture = source.__wrapped__(mp)
        fixture_data = next(fixture)
        try:
            with Session(fixture_data['engine']) as db:
                db.get(CatalogItem, 1).sku_code = 'CAFE-001'
                db.commit()
            paid, sale_id = checkout(fixture_data)
            result = deliver(fixture_data, sale_id)
            require(result['synced'] == 1, 'actual POS outbox sale not acknowledged by Inventory: ' + str(result))
            original = by_kind(fixture_data, 'inventory.sale_completed')
            wire = json.loads(original.payload_json)
            require(wire['lines'] == [{'external_product_id':'CAFE-001','quantity':3.0}], 'original canonical sales line mismatch')
            refund1 = explicit_refund(fixture_data, paid, disposition='no_stock_change')
            require(by_kind(fixture_data, 'inventory.sale_returned') is None, 'financial refund generated physical stock event')
            refund2 = explicit_refund(fixture_data, paid, disposition='waste')
            waste = by_kind(fixture_data, 'inventory.sale_returned')
            require(waste is not None, 'explicit waste refund did not queue evidence')
            require(deliver(fixture_data, waste.id)['synced'] == 1, 'actual waste evidence failed transport')
            waste_wire = json.loads(by_kind(fixture_data, 'inventory.sale_returned').payload_json)
            require(waste_wire['lines'] == [{'external_product_id':'CAFE-001','quantity':1.0,'inventory_disposition':'waste'}], 'waste line mismatch')
            require(Decimal(str(refund1['refunded_amount'])) == Decimal(str(refund2['refunded_amount'])) == Decimal('25'), 'partial refund amounts differ from paid quantity')
            require(Decimal(str(paid['total_amount'])) == Decimal('75'), 'actual POS order amount mismatch')
            dump('pos_wire.json', {'net_revenue':'25.00','sale':wire,'waste':waste_wire,'order_uuid':paid['order_uuid'],'business_date':fixture_data['day'].isoformat(),'refund_ids':[refund1['id'],refund2['id']]})
            print('PASS POS actual payment 75, refunds 25 + 25, net revenue 25; actual Inventory acknowledgement')
        finally:
            fixture.close()


def inventory_stage():
    tempdir()
    import httpx
    from sqlalchemy import select
    from app.db.session import SessionLocal
    from app.models.operations import IntegrationEvent
    from app.models.inventory import StockMovement, StockBalance
    from app.models.production import PosSaleEvent
    from app.services.integration_worker import accounting_envelope, _accounting_payload, process_event, reconcile_accounting_reviews, utcnow
    data, seed = read('pos_wire.json'), read('inventory_seed.json')
    base = os.environ['CHAIN_INVENTORY_URL'] + '/api/v1/integrations/pos/events'
    headers = {'X-Integration-Token':os.environ['POS_INTEGRATION_TOKEN']}
    with httpx.Client(timeout=15) as http:
        sale_wire, waste_wire = data['sale'], data['waste']
        require(http.post(base,json=sale_wire).status_code==401,'unauthenticated sale was accepted')
        sale_repeat = http.post(base,json=sale_wire,headers=headers)
        require(sale_repeat.status_code==201,'sale replay failed')
        waste_repeat = http.post(base,json=waste_wire,headers=headers)
        require(waste_repeat.status_code==201,'waste replay failed')
        changed = {**sale_wire,'lines':[{'external_product_id':'CAFE-001','quantity':4}]}
        require(http.post(base,json=changed,headers=headers).status_code==409,'changed sale not rejected')
        with SessionLocal() as db:
            sale = db.scalar(select(PosSaleEvent).where(PosSaleEvent.external_event_id==sale_wire['external_event_id']))
            waste = db.scalar(select(PosSaleEvent).where(PosSaleEvent.external_event_id==waste_wire['external_event_id']))
            require(sale_repeat.json()['id']==sale.id and waste_repeat.json()['id']==waste.id, 'replay changed identities')
            require(waste.reversal_of_event_id==sale.id and waste.stock_document_id is None,'waste incorrectly changed physical stock')
            rows = db.scalars(select(StockMovement).where(StockMovement.document_id==sale.stock_document_id)).all()
            require(len(rows)==1 and rows[0].quantity==Decimal('-6') and rows[0].book_value_delta==Decimal('-30'),'valued stock movement mismatch')
            balance=db.scalar(select(StockBalance).where(StockBalance.item_id==seed['ingredient'],StockBalance.location_id==seed['location']))
            require(balance.quantity==Decimal('94'),'unexpected remaining stock after refund or replay')
            ev=db.scalars(select(IntegrationEvent).where(IntegrationEvent.event_type=='inventory.pos_sale_consumed')).one()
            require(ev.payload['sale_id']==data['order_uuid'] and ev.payload['stock_document_id']==sale.stock_document_id and Decimal(ev.payload['total_cost'])==Decimal('30'),'actual event did not preserve cost provenance')
            envelope=accounting_envelope(ev,_accounting_payload(db,ev))
            require(Decimal(str(envelope['payload']['data']['total_cost']))==Decimal('30'), 'actual envelope lost cost')
            ev.status='processing'; ev.locked_by='fictional-worker'; ev.locked_at=utcnow(); db.commit()
            ev=process_event(db,ev.id,'fictional-worker',endpoints={'accounting':os.environ['CHAIN_ACCOUNTING_URL']})
            require(ev.status=='completed', 'actual Accounting intake delivery failed: '+str(ev.last_error))
            status=reconcile_accounting_reviews(db,endpoints={'accounting':os.environ['CHAIN_ACCOUNTING_URL']})
            require(status['checked']==1 and status['confirmed']==0,'delivery was mistaken for a posted journal')
            db.refresh(ev)
            require(ev.payload['accounting_reconciliation']['ledger_posting_confirmed'] is False,'premature posting claim')
            dump('inventory_wire.json',{'envelope':envelope,'event_id':ev.id,'document_id':sale.stock_document_id,'review_id':ev.payload['accounting_intake']['review_id']})
    print('PASS Inventory actual stock consumption 6 units/cost 30, no stock recreated, actual Accounting delivery unposted')


def accounting_stage():
    tempdir()
    import httpx
    from app.db.database import SessionLocal
    from app.models.entities import JournalEntry, JournalLine, IntegrationReviewItem, MoneyTransaction
    from app.schemas.integration_review import IntegrationReviewDecision
    from app.services.integration_review_service import accept_item
    data=read('inventory_wire.json'); pos=read('pos_wire.json')
    base=os.environ['CHAIN_ACCOUNTING_URL']+'/api/integration-review'
    headers={'X-Integration-Api-Key':os.environ['INTEGRATION_API_KEY']}
    with httpx.Client(timeout=15) as http:
        require(http.post(base+'/service-intake',json=data['envelope']).status_code==401,'unauthenticated intake accepted')
        repeat=http.post(base+'/service-intake',json=data['envelope'],headers=headers)
        require(repeat.status_code==200 and str(repeat.json()['id'])==data['review_id'],'replay changed review identity')
        with SessionLocal() as db:
            row=db.get(IntegrationReviewItem,int(data['review_id']))
            require(row is not None and row.status=='ready_for_review' and Decimal(str(row.amount))==Decimal('30'),'incorrect COGS proposal')
            require(db.query(JournalEntry).count()==0 and db.query(MoneyTransaction).count()==0,'intake created financial records')
            accepted=accept_item(db,row.id,IntegrationReviewDecision(transaction_date=pos['business_date']),'fictional-reviewer')
            posted=accepted['accepted_journal_entry_id']
            require(posted is not None,'review did not create journal')
            second=accept_item(db,row.id,IntegrationReviewDecision(transaction_date=pos['business_date']),'fictional-reviewer')
            require(second['accepted_journal_entry_id']==posted and db.query(JournalEntry).count()==1,'review replay duplicated journal')
            lines=db.query(JournalLine).filter_by(journal_entry_id=posted).all()
            require(len(lines)==2 and sum(Decimal(str(r.debit or 0)) for r in lines)==sum(Decimal(str(r.credit or 0)) for r in lines)==Decimal('30'),'unbalanced or incorrect journal')
            require(db.query(MoneyTransaction).count()==0,'stock valuation became cash movement')
        proof=http.get(base+'/service-status',params={'source_event_id':data['event_id']},headers=headers)
        require(proof.status_code==200 and proof.json()['ledger_posting_confirmed'] is True,'authoritative posting proof missing')
        altered=json.loads(json.dumps(data['envelope'])); altered['payload']['data']['total_cost']='31'; altered['payload']['data']['lines'][0]['cost']='31'
        conflict=http.post(base+'/service-intake',json=altered,headers=headers)
        dump('changed_replay.json',{'status':conflict.status_code,'id':conflict.json().get('id'),'original_id':data['review_id']})
        print('PASS Accounting actual authenticated same-envelope replay, isolated review decision, one balanced posted journal, no cash movement')
        require(conflict.status_code == 400, 'changed Inventory cost was incorrectly acknowledged')
        with SessionLocal() as db:
            require(db.query(IntegrationReviewItem).count()==db.query(JournalEntry).count()==1,'changed replay modified original journal evidence')
        require(Decimal(pos['net_revenue'])==Decimal('25'),'net POS revenue changed independently of stock cost')
        print('PASS changed replay rejected with HTTP',conflict.status_code)


def inventory_verify():
    tempdir()
    from app.db.session import SessionLocal
    from app.models.operations import IntegrationEvent
    from app.services.integration_worker import reconcile_accounting_reviews
    data=read('inventory_wire.json')
    with SessionLocal() as db:
        event=db.get(IntegrationEvent,data['event_id'])
        # Simulate elapsed polling interval, not a real source or journal mutation.
        event.payload={**event.payload,'accounting_reconciliation':{**event.payload['accounting_reconciliation'],'checked_at':'2000-01-01T00:00:00+00:00'}}
        db.commit()
        result=reconcile_accounting_reviews(db,endpoints={'accounting':os.environ['CHAIN_ACCOUNTING_URL']})
        db.refresh(event)
        require(result['confirmed']==1 and event.payload['accounting_reconciliation']['ledger_posting_confirmed'] is True,'Inventory did not verify authoritative journal')
    print('PASS Inventory verified actual authoritative posted status, only after independent review')


def port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0)); return s.getsockname()[1]


def read_parent(path, name):
    return json.loads((path / name).read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--accounting-sha', required=True, help='Exact reviewed Accounting candidate SHA')
    args = parser.parse_args()
    pins = {**PINS, 'accounting-program-online': args.accounting_sha}
    for repo, pin in pins.items():
        checkout = ROOT / repo
        require(subprocess.check_output(['git','-C',str(checkout),'rev-parse','HEAD'],text=True).strip()==pin, 'checkout SHA mismatch: '+repo)
        require(subprocess.run(['git','-C',str(checkout),'diff','--quiet','HEAD','--']).returncode==0, 'tracked checkout must be clean: '+repo)
        require(not (checkout/'backend/.env').exists() and not (checkout/'.env').exists(), 'refuse checkout containing .env')
        require((checkout/'backend/.venv/bin/python').is_file(), 'install exact test dependencies in '+repo+'/backend/.venv')
    with tempfile.TemporaryDirectory(prefix='oasis-fictional-cogs-', dir='/tmp') as td:
        temp=Path(td); key=secrets.token_hex(32); pos_token=secrets.token_hex(32)
        inv_port,acc_port=port(),port()
        require(inv_port!=acc_port,'port collision')
        inv,acc=f'http://127.0.0.1:{inv_port}',f'http://127.0.0.1:{acc_port}'
        servers=[]
        def launch(repo,mode,*args,server=False):
            base=ROOT/repo/'backend'; command=[str(base/'.venv/bin/python'),str(Path(__file__).resolve()),mode,*map(str,args)]
            env=child_env(repo,temp,key,pos_token,inv,acc)
            if server:
                p=subprocess.Popen(command,cwd=base,env=env);servers.append(p);return p
            subprocess.run(command,cwd=base,env=env,check=True,timeout=90)
        def wait_server(p,port):
            for _ in range(200):
                require(p.poll() is None,'server exited before ready')
                try:
                    with socket.create_connection(('127.0.0.1',port),timeout=.2): return
                except OSError: time.sleep(.1)
            raise TimeoutError('loopback startup timed out')
        try:
            p=launch('inventory-procurement','inventory-server',inv_port,server=True);wait_server(p,inv_port)
            p=launch('accounting-program-online','accounting-server',acc_port,server=True);wait_server(p,acc_port)
            launch('pos-cloud-online','pos-stage');launch('inventory-procurement','inventory-stage');launch('accounting-program-online','accounting-stage');launch('inventory-procurement','inventory-verify')
            result=read_parent(temp,'changed_replay.json')
            require(result['status']==400 and result['id'] is None,'changed event acknowledged')
            print('PASS exact protected cost replay: HTTP 400, no replacement review')
        finally:
            for p in servers:
                if p.poll() is None:p.terminate()
            for p in servers:
                try:p.wait(timeout=5)
                except subprocess.TimeoutExpired:p.kill();p.wait()


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='inventory-server':inventory_server(int(sys.argv[2]))
    elif len(sys.argv)>1 and sys.argv[1]=='accounting-server':accounting_server(int(sys.argv[2]))
    elif len(sys.argv)>1 and sys.argv[1] in ('pos-stage','inventory-stage','accounting-stage','inventory-verify'):
        {'pos-stage':pos_stage,'inventory-stage':inventory_stage,'accounting-stage':accounting_stage,'inventory-verify':inventory_verify}[sys.argv[1]]()
    else:main()
