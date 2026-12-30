"""POS shift references. A review decision is never a cash posting or proof of who counted."""
import json
from datetime import date
from decimal import Decimal, InvalidOperation

from app.core.settings import settings
from app.models.entities import AuditEvent, FinancialAccount
from app.services.auth_service import is_integration_username

KIND = 'register_reconciliation'
PREFIX = 'pos:' + KIND + ':'
INVALID = 'Register close requires the original dated shift, drawer and exact counted amount.'


def _money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not 0 <= amount < 10**12 or amount != amount.quantize(Decimal('0.01')):
            raise ValueError
        return amount
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(INVALID) from None


def document(payload):
    if not isinstance(payload, dict):
        raise ValueError(INVALID)
    day = payload.get('reconciliation_date')
    code = payload.get('shift_name')
    account = payload.get('financial_account_id')
    try:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError(INVALID) from None
    if (not isinstance(code, str) or not code.strip() or code != code.strip() or len(PREFIX + code) > 120
            or type(account) is not int or not 0 < account <= 2147483647
            or payload.get('status') != 'counted' or payload.get('currency', 'PHP') != 'PHP'):
        raise ValueError(INVALID)
    amount = _money(payload.get('actual_counted'))
    lines = payload.get('lines')
    if (not isinstance(lines, list) or not lines or not all(isinstance(line, dict) for line in lines)
            or sum(_money(line.get('amount')) for line in lines) != amount):
        raise ValueError(INVALID)
    return {'event': PREFIX + code, 'account': account, 'date': day, 'cents': int(amount * 100)}


def _drawer(db, account):
    row = db.query(FinancialAccount.currency, FinancialAccount.account_type, FinancialAccount.is_active).filter_by(id=account).one_or_none()
    if not row or not row.is_active or row.currency != 'PHP' or row.account_type != 'cash_drawer':
        raise ValueError('Check the active PHP drawer assigned to this register.')
    return row.currency


def intake(db, proposal, sender):
    if (not sender or sender.username != settings.integration_username or not sender.is_active
            or sender.must_change_password or not sender.id or proposal.source_app != 'pos'
            or proposal.source_entity_type != KIND or proposal.financial_effect != 'reference_only'):
        raise ValueError('Register closes require authenticated POS review intake.')
    proof = document(proposal.payload)
    if (proposal.source_event_id != proof['event'] or proposal.idempotency_key != proof['event']
            or proposal.source_revision != 1 or proposal.proposed_account_id != proof['account']
            or proposal.currency != 'PHP' or _money(proposal.amount) * 100 != proof['cents']):
        raise ValueError(INVALID)
    return {**proof, 'currency': _drawer(db, proof['account'])}


def decision(db, row, request, reviewer, username):
    if (not reviewer or not reviewer.id or reviewer.username != username or not reviewer.is_active
            or reviewer.must_change_password or is_integration_username(username)):
        raise ValueError('A signed-in Accounting reviewer is required.')
    payload = json.loads(row.payload_json)
    proof = document(payload)
    links = json.loads(row.proposed_links_json)
    if (not isinstance(links, dict) or links.get('target_type') != 'pos_register_reconciliation'
            or links.get('target_id') != proof['date'] + ':' + payload['shift_name']
            or links.get('transaction_date') != proof['date'] or links.get('shift_name') != payload['shift_name']
            or links.get('status') != 'counted' or _money(links.get('actual_counted')) * 100 != proof['cents']
            or row.source_event_id != proof['event'] or row.idempotency_key != proof['event']
            or row.financial_effect != 'reference_only' or row.source_revision != 1
            or row.currency != 'PHP' or row.proposed_account_id != proof['account']
            or _money(row.amount) * 100 != proof['cents'] or request.transaction_date != proof['date']
            or request.account_id not in (None, proof['account'])):
        raise ValueError(INVALID)
    _drawer(db, proof['account'])
    return {**proof, 'role': reviewer.role}


def receipt(db, result):
    """Only server-recorded snapshots count. Do not resolve usernames against today's roles."""
    proof = document(result['payload'])
    audits = db.query(AuditEvent).filter_by(entity_type='integration_review_item', entity_id=result['id'],
        source_app='pos', correlation_id=result['source_event_id']).filter(
            AuditEvent.action.in_(('intake_validated', 'accepted'))).all()
    evidence = {'source_event_id': None, 'currency_at_intake': None, 'owner_review_recorded': None,
                'reviewer_staff_id': None, 'pos_event_uuid': None, 'cash_posting': 'unverified',
                'review_state': result['status']}
    senders = [a for a in audits if a.action == 'intake_validated']
    reviews = [a for a in audits if a.action == 'accepted']
    if len(senders) != 1 or not senders[0].user_id:
        return evidence
    try:
        source = json.loads(senders[0].after_json)['register_close']
        if source != {**proof, 'currency': 'PHP'}:
            return evidence
        evidence.update(source_event_id=proof['event'], currency_at_intake=source['currency'])
        if (result['status'] == 'accepted' and len(reviews) == 1 and result['reviewed_at']
                and result['validation'].get('result') == 'reference_linked'
                and result['validation'].get('target_type') == 'pos_register_reconciliation'
                and result['validation'].get('target_id') == result['proposed_links']['target_id']):
            review = reviews[0]
            snapshot = json.loads(review.after_json)['register_close']
            role = snapshot.pop('role')
            if (review.user_id and review.user_id != senders[0].user_id and review.username == result['reviewed_by']
                    and snapshot == {**proof, 'reviewed_at': result['reviewed_at']} and isinstance(role, str) and role):
                evidence['owner_review_recorded'] = role == 'owner'
    except (KeyError, ValueError, TypeError, AttributeError):
        pass
    return evidence
