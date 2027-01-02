"""Exact POS #185 pure projector and sender fixture through real Accounting intake/acceptance.

The JSON fixture was emitted from the reviewed POS project_candidates and three
actual sync_service HTTP body constructors using fixed fictional snapshots and
clock. POS #185's hosted tests separately exercise real checkout/refund.
"""
import copy
import json
from io import BytesIO
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.api import parent_chiller_source as transport
from app.api.integrations_pos_review import cashflow
from app.db.database import Base
from app.models.entities import (
    AccountMappingRule,
    ChartAccount,
    FinancialAccount,
    IntegrationReviewItem,
    JournalEntry,
    MoneyTransaction,
)
from app.schemas.integration_review import IntegrationReviewDecision
from app.services import chiller_ledger_evidence as evidence
from app.services import integration_review_service as integration
from app.services.integration_linkage_audit_service import accepted_linkage_audit

FIX = json.loads((Path(__file__).parent / 'fixtures' / 'pos_chiller_settlement_candidates_185.json').read_text())
DAY = date(2026, 12, 30)
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
SCOPE = {'cash': {71: 'FICT-CHILLER'}, 'gcash': {72: 'FICT-GCASH'}}


@pytest.fixture
def data(monkeypatch):
    monkeypatch.setattr(evidence, '_moment', lambda: NOW)
    monkeypatch.setattr(integration, '_now_iso', lambda: (NOW - timedelta(seconds=30)).isoformat())
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([
            FinancialAccount(id=71, name='Fictional Chiller', code='FICT-CHILLER', account_type='cash_drawer',
                             currency='PHP', is_active=True, current_balance=0),
            FinancialAccount(id=72, name='Fictional Wallet', code='FICT-GCASH', account_type='ewallet',
                             currency='PHP', is_active=True, current_balance=0),
            ChartAccount(code='FICT-CASH', name='Fictional Cash', account_type='asset', is_active=True),
            ChartAccount(code='FICT-SALES', name='Fictional Sales', account_type='income', is_active=True),
            AccountMappingRule(module_slug='pos', category='POS Settlement', direction='in',
                               debit_account_code='FICT-CASH', credit_account_code='FICT-SALES', is_active=True),
            AccountMappingRule(module_slug='pos', category='POS Refund', direction='out',
                               debit_account_code='FICT-SALES', credit_account_code='FICT-CASH', is_active=True),
        ])
        db.commit()
        for body in FIX['bodies']:
            review = cashflow(body, db, None)
            assert review['status'] == 'ready_for_review' and not review['accepted_transaction_id']
        assert db.query(MoneyTransaction).count() == 0
    yield engine
    engine.dispose()


def accept(engine, *, count=4):
    with Session(engine) as db:
        rows = db.query(IntegrationReviewItem).order_by(IntegrationReviewItem.id).all()
        for row in rows[:count]:
            decision = IntegrationReviewDecision(transaction_date=DAY.isoformat())
            result = integration.accept_item(db, row.id, decision, 'fictional-owner')
            assert result['status'] == 'accepted'
    return engine


def read(engine, envelope=None, *, scope=SCOPE, day=DAY, pin=None):
    queries = []
    def capture(connection, cursor, statement, *args):
        queries.append(statement)
    event.listen(engine, 'before_cursor_execute', capture)
    try:
        with Session(engine) as db:
            result = evidence.verify_candidates(db, envelope if envelope is not None else FIX['envelope'],
                day=day, mapping_revision='fictional-chiller-v1', mapping_sha256=pin or 'a' * 64,
                account_scope=scope)
    finally:
        event.remove(engine, 'before_cursor_execute', capture)
    assert all(sql.lstrip().upper().startswith('SELECT') for sql in queries)
    return result


def test_actual_receiver_and_acceptance_prove_cash_and_online_refunds(data):
    assert read(data) is None
    accept(data, count=3)
    assert read(data) is None
    accept(data)
    result = read(data)
    assert result['coverage'] == 'matched_chiller_ledger_receipts'
    assert result['sale_day'] == DAY.isoformat()
    assert result['tenders'] == {
        'cash': {'receipt_count': 1, 'ledger_net_centavos': 2500},
        'gcash': {'receipt_count': 1, 'ledger_net_centavos': 2500},
    }
    assert 'FICT-' not in json.dumps(result)
    with Session(data) as db:
        assert db.query(MoneyTransaction).count() == 4
        assert db.query(IntegrationReviewItem).count() == 4
        assert db.query(JournalEntry).count() == 2


@pytest.mark.parametrize('field,value', [
    ('module', 'restaurant'),
    ('reference_no', 'FICT-SAME-AMOUNT-DIFFERENT-RECEIPT'),
    ('linked_record_type', 'different_source'),
    ('linked_record_id', 987654321),
])
def test_general_linkage_audit_binds_pos_drawer_receipt_without_journal(data, field, value):
    # Real POS review intake and acceptance produces a cash drawer movement
    # with no journal and an exact original transaction reference.
    accept(data)
    with Session(data) as db:
        row = db.query(IntegrationReviewItem).filter_by(
            financial_effect='cash_in', proposed_account_id=71).one()
        tx = db.get(MoneyTransaction, row.accepted_transaction_id)
        assert row.accepted_journal_entry_id is None
        before = accepted_linkage_audit(db, source_app='pos')
        assert before['verified_record_links'] == 4 and before['needs_review'] == 0
        with db.begin_nested() as savepoint:
            setattr(tx, field, value)
            db.flush()
            result = accepted_linkage_audit(db, source_app='pos')
            assert result['verified_record_links'] == 3
            assert result['needs_review'] == 1
            assert result['by_state']['pos_source_mismatch'] == 1
            assert result['findings'][0]['review_id'] == row.id
            assert result['findings'][0]['target_kind'] == 'transaction'
            savepoint.rollback()
        assert accepted_linkage_audit(db, source_app='pos')['verified_record_links'] == 4
        assert db.query(MoneyTransaction).count() == 4
        assert db.query(IntegrationReviewItem).count() == 4


@pytest.mark.parametrize('alias', ['fict online ref', 'FICT.ONLINE/REF', 'fict_online_ref'])
def test_differently_formatted_manual_receipt_conflicts(data, alias):
    accept(data)
    assert read(data) is not None
    with Session(data) as db:
        db.add(MoneyTransaction(transaction_date=DAY.isoformat(), direction='in', financial_account_id=72,
            module='restaurant', category='Manual', subcategory='sales', amount=50,
            payment_method='gcash', reference_no=alias, status='posted'))
        db.commit()
    assert read(data) is None


@pytest.mark.parametrize('accepted', [False, True])
def test_actual_intake_with_normalized_reference_twin_holds(data, accepted):
    accept(data)
    assert read(data) is not None
    with Session(data) as db:
        duplicate = dict(FIX['bodies'][2], reference_no='fict online ref',
                         external_id='fict online ref', linked_record_id=99)
        review = cashflow(duplicate, db, None)
        assert review['status'] == 'ready_for_review'
        if accepted:
            assert integration.accept_item(db, review['id'],
                IntegrationReviewDecision(transaction_date=DAY.isoformat()), 'fictional-owner')['status'] == 'accepted'
    assert read(data) is None


@pytest.mark.parametrize('kind', [
    'stale', 'future', 'pin', 'no_data', 'wrong_date', 'mixed', 'duplicate',
    'refund_misbinding', 'wrong_total', 'legacy_cash', 'duplicate_reference',
    'wrong_scope', 'extra_field', 'no_receipts',
])
def test_invalid_producer_contract_holds(data, kind):
    accept(data)
    envelope = copy.deepcopy(FIX['envelope'])
    scope = SCOPE
    if kind == 'stale': envelope['observed_at'] = (NOW - timedelta(minutes=3)).isoformat()
    elif kind == 'future': envelope['observed_at'] = (NOW + timedelta(seconds=2)).isoformat()
    elif kind == 'pin': envelope['mapping_sha256'] = 'b' * 64
    elif kind == 'wrong_date': envelope['sale_day'] = '2026-12-29'
    elif kind == 'mixed': envelope['receipts'][0]['settlements'][1]['payment_method'] = 'gcash'
    elif kind == 'duplicate': envelope['receipts'].append(envelope['receipts'][0])
    elif kind == 'refund_misbinding': envelope['receipts'][1]['settlements'][1]['linked_record_id'] += 1000
    elif kind == 'wrong_total': envelope['receipts'][0]['pos_net_centavos'] += 1
    elif kind == 'legacy_cash':
        candidate = envelope['receipts'][0]['settlements'][0]
        candidate['external_id'] = candidate['reference_no']
        candidate['source_event_id'] = evidence.PREFIX + candidate['reference_no']
    elif kind == 'duplicate_reference': envelope['receipts'][0]['settlements'][1]['reference_no'] = envelope['receipts'][0]['settlements'][0]['reference_no']
    elif kind == 'wrong_scope': scope = {'cash': {71: 'OTHER'}, 'gcash': {72: 'FICT-GCASH'}}
    elif kind == 'extra_field': envelope['receipts'][0]['settlements'][0]['unknown'] = 'changed'
    elif kind == 'no_receipts': envelope['receipts'] = []
    elif kind == 'no_data': envelope = {}
    assert read(data, envelope, scope=scope) is None


@pytest.mark.parametrize('case', [
    'missing', 'pending', 'review_amount', 'changed_reference', 'changed_raw_date',
    'changed_raw_link', 'changed_raw_account', 'malformed_payload', 'duplicate_json',
    'wrong_tx_amount', 'wrong_tx_account', 'wrong_tx_method', 'wrong_tx_direction',
    'wrong_tx_date', 'wrong_tx_module', 'wrong_tx_reference', 'wrong_tx_link',
    'tx_reversed', 'reversal_child', 'duplicate_tx', 'duplicate_review_link',
    'journal_reversed', 'journal_reference', 'journal_reversal_child',
    'inactive_account', 'changed_account_code',
])
def test_changed_accepted_record_holds_entire_source(data, case):
    accept(data)
    with Session(data) as db:
        row = db.query(IntegrationReviewItem).filter_by(financial_effect='cash_out', proposed_account_id=72).one()
        tx = db.get(MoneyTransaction, row.accepted_transaction_id)
        journal = db.get(JournalEntry, row.accepted_journal_entry_id)
        raw = json.loads(row.payload_json)
        if case == 'missing': row.accepted_transaction_id = None
        elif case == 'pending': row.status = 'ready_for_review'
        elif case == 'review_amount': row.amount += 1
        elif case == 'changed_reference': raw['reference_no'] = 'OTHER-REF'
        elif case == 'changed_raw_date': raw['transaction_date'] = '2026-12-29'
        elif case == 'changed_raw_link': raw['linked_record_id'] += 100
        elif case == 'changed_raw_account': raw['financial_account_id'] = 71
        elif case == 'wrong_tx_amount': tx.amount += 1
        elif case == 'wrong_tx_account': tx.financial_account_id = 71
        elif case == 'wrong_tx_method': tx.payment_method = 'cash'
        elif case == 'wrong_tx_direction': tx.direction = 'in'
        elif case == 'wrong_tx_date': tx.transaction_date = '2026-12-29'
        elif case == 'wrong_tx_module': tx.module = 'restaurant'
        elif case == 'wrong_tx_reference': tx.reference_no = 'SAME-AMOUNT-WRONG-REFERENCE'
        elif case == 'wrong_tx_link': tx.linked_record_id += 100
        elif case == 'tx_reversed': tx.is_reversed = True
        elif case in ('reversal_child', 'duplicate_tx'):
            db.add(MoneyTransaction(financial_account_id=72, direction='out', amount=tx.amount,
                status='posted', reference_no=tx.reference_no if case == 'duplicate_tx' else 'FICT-REVERSAL',
                reversed_from_id=tx.id if case == 'reversal_child' else None))
        elif case == 'duplicate_review_link':
            other = db.query(IntegrationReviewItem).filter(IntegrationReviewItem.id != row.id).first()
            other.accepted_transaction_id = tx.id
        elif case == 'journal_reversed': journal.is_reversed = True
        elif case == 'journal_reference': journal.reference_no = 'OTHER-JOURNAL'
        elif case == 'journal_reversal_child':
            db.add(JournalEntry(source_module='pos', status='posted', reversed_from_id=journal.id))
        elif case == 'inactive_account': db.get(FinancialAccount, 72).is_active = False
        elif case == 'changed_account_code': db.get(FinancialAccount, 72).code = 'OTHER-ACCOUNT'
        row.payload_json = json.dumps(raw)
        if case == 'malformed_payload': row.payload_json = 'INVALID'
        elif case == 'duplicate_json': row.payload_json = '{"amount":25,' + row.payload_json[1:]
        db.commit()
    assert read(data) is None


def test_empty_database_does_not_report_a_verified_zero(data):
    with Session(data) as db:
        for row in db.query(IntegrationReviewItem).all():
            db.delete(row)
        db.commit()
    assert read(data) is None


OPERATIONS_KEY = 'Fict-Operations-9L2uNq5zJ8vT1sD7wC0bR3xA'
POS_KEY = 'Fict-Manifest-5K3vPx2nD8wR6sB0aT7hV1jQ'


def bind_transport(monkeypatch):
    monkeypatch.setenv('ACCOUNTING_PARENT_CHILLER_SOURCE_ENABLED', 'true')
    monkeypatch.setenv('ACCOUNTING_CHILLER_PROPERTY_ID', '253718')
    monkeypatch.setenv('ACCOUNTING_CHILLER_MAPPING_REVISION', 'fictional-chiller-v1')
    monkeypatch.setenv('ACCOUNTING_CHILLER_MAPPING_SHA256', 'a' * 64)
    raw = json.dumps(SCOPE, sort_keys=True)
    monkeypatch.setenv('ACCOUNTING_CHILLER_ACCOUNT_SCOPE_JSON', raw)
    monkeypatch.setenv('ACCOUNTING_CHILLER_ACCOUNT_SCOPE_SHA256', sha256(raw.encode()).hexdigest())
    monkeypatch.setenv('ACCOUNTING_PARENT_CHILLER_KEY', OPERATIONS_KEY)
    monkeypatch.setenv('POS_CHILLER_MANIFEST_KEY', POS_KEY)


def chiller_request(*, key=OPERATIONS_KEY, peer='127.0.0.1', forwarded=False, query=b'', duplicate=False):
    headers = [(b'x-parent-chiller-key', key.encode())] if key else []
    if duplicate:
        headers *= 2
    if forwarded:
        headers.append((b'x-real-ip', b'127.0.0.1'))
    return Request({'type': 'http', 'method': 'GET', 'scheme': 'http',
                    'path': '/api/integrations/reception/parent-chiller-receipts', 'query_string': query,
                    'headers': headers, 'client': (peer, 1234), 'server': ('127.0.0.1', 8000)})


def mock_pos(monkeypatch, body=None, *, status=200):
    class Response(BytesIO):
        def getheader(self, name, default=''):
            return {'content-type': 'application/json', 'cache-control': 'private, no-store'}.get(name.lower(), default)
    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ('127.0.0.1', 8100, 2)
        def request(self, method, path, headers):
            assert method == 'GET' and path == transport.POS_PATH
            assert headers['X-POS-Chiller-Manifest-Key'] == POS_KEY
            assert 'X-Parent-Chiller-Key' not in headers
        def getresponse(self):
            response = Response(json.dumps(body if body is not None else {
                'property_id': '253718', 'candidates': FIX['envelope']}).encode())
            response.status = status
            return response
        def close(self):
            pass
    monkeypatch.setattr(transport.http.client, 'HTTPConnection', Connection)


def test_actual_accounting_reader_and_receiver_return_aggregate_only(data, monkeypatch):
    bind_transport(monkeypatch)
    mock_pos(monkeypatch)
    with Session(data) as db:
        assert transport.parent_chiller(chiller_request(), db).status_code == 503
    accept(data)
    with Session(data) as db:
        response = transport.parent_chiller(chiller_request(), db)
        assert response.status_code == 200 and response.headers['cache-control'] == 'private, no-store'
        body = json.loads(response.body)
        assert body == {
            'property_id': '253718', 'business_date': DAY.isoformat(),
            'coverage': 'matched_chiller_ledger_receipts', 'currency': 'PHP',
            'observed_at': NOW.isoformat(), 'scope_revision': transport.configuration()[3],
            'tenders': {'cash': {'receipt_count': 1, 'ledger_net_centavos': 2500},
                        'gcash': {'receipt_count': 1, 'ledger_net_centavos': 2500}},
        }
        assert 'FICT-' not in json.dumps(body) and 'refund_id' not in json.dumps(body)


def test_transport_with_ambiguous_alias_returns_no_aggregate(data, monkeypatch):
    bind_transport(monkeypatch)
    mock_pos(monkeypatch)
    accept(data)
    with Session(data) as db:
        assert transport.parent_chiller(chiller_request(), db).status_code == 200
    with Session(data) as db:
        duplicate = dict(FIX['bodies'][2], reference_no='fict.online/ref',
                         external_id='fict.online/ref', linked_record_id=99)
        assert cashflow(duplicate, db, None)['status'] == 'ready_for_review'
    with Session(data) as db:
        response = transport.parent_chiller(chiller_request(), db)
        assert response.status_code == 503
        assert response.headers['cache-control'] == 'private, no-store'
        assert json.loads(response.body) == {'detail': 'Chiller source unavailable'}


@pytest.mark.parametrize('kind', ['wrong_property', 'extra_private_field', 'stale', 'no_data', 'http_failure'])
def test_invalid_pos_transport_fails_closed(data, monkeypatch, kind):
    bind_transport(monkeypatch)
    accept(data)
    body = {'property_id': '253718', 'candidates': copy.deepcopy(FIX['envelope'])}
    if kind == 'wrong_property': body['property_id'] = 'other'
    elif kind == 'extra_private_field': body['guest'] = 'Fictional guest'
    elif kind == 'stale': body['candidates']['observed_at'] = (NOW - timedelta(minutes=3)).isoformat()
    elif kind == 'no_data': body['candidates'] = None
    mock_pos(monkeypatch, body, status=503 if kind == 'http_failure' else 200)
    with Session(data) as db:
        assert transport.parent_chiller(chiller_request(), db).status_code == 503


def test_accounting_transport_rejects_forwarded_public_disabled_wrong_and_reused_keys(data, monkeypatch):
    bind_transport(monkeypatch)
    for req, expected in [(chiller_request(peer='192.0.2.1'), 404), (chiller_request(forwarded=True), 404),
                          (chiller_request(query=b'date=2026-01-01'), 404), (chiller_request(key='wrong'), 401),
                          (chiller_request(key=None), 401), (chiller_request(duplicate=True), 401)]:
        with Session(data) as db:
            response = transport.parent_chiller(req, db)
            assert response.status_code == expected and response.headers['cache-control'] == 'private, no-store'
    monkeypatch.setenv('POS_CHILLER_MANIFEST_KEY', OPERATIONS_KEY)
    with Session(data) as db:
        assert transport.parent_chiller(chiller_request(), db).status_code == 503
    monkeypatch.setenv('ACCOUNTING_PARENT_CHILLER_SOURCE_ENABLED', 'false')
    with Session(data) as db:
        assert transport.parent_chiller(chiller_request(), db).status_code == 404
