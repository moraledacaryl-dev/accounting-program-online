"""POS shift references. A review decision is never a cash posting or proof of who counted."""
import hashlib
import json
import os
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from app.core.settings import settings
from app.models.entities import AuditEvent, ExternalEmployeeReference, FinancialAccount, User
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


UUID_PREFIX = 'pos:register_close_uuid:'
V2_FIELDS = {'financial_account_id', 'reconciliation_date', 'shift_name', 'actual_counted', 'status',
             'counted_by', 'notes', 'lines', 'currency', 'close_identity'}


def strict_key(payload):
    identity = payload.get('close_identity')
    if (os.getenv('ACCOUNTING_POS_REGISTER_CLOSE_V2_ENABLED') != 'true'
            or set(payload) != V2_FIELDS or payload['currency'] != 'PHP'
            or not isinstance(identity, dict) or set(identity) != {'version', 'event_uuid', 'closer_staff_id'}
            or type(identity['version']) is not int or identity['version'] != 2
            or type(identity['closer_staff_id']) is not int or identity['closer_staff_id'] <= 0
            or not isinstance(identity['event_uuid'], str)):
        raise ValueError(INVALID)
    try:
        event = UUID(identity['event_uuid'])
    except ValueError:
        raise ValueError(INVALID) from None
    if str(event) != identity['event_uuid'] or event.version != 4:
        raise ValueError(INVALID)
    return UUID_PREFIX + str(event)


def _binding(db, payload):
    # Bind the original import and exact wire to the intake audit without copying
    # personal fields into general audit results. Never rebind a retry.
    refs = db.query(ExternalEmployeeReference).filter_by(
        external_source='hidden_oasis_staff_payroll',
        source_staff_id=str(payload['close_identity']['closer_staff_id'])).limit(2).all()
    if len(refs) != 1 or not refs[0].active or not refs[0].employee_code.strip():
        raise ValueError('Review the active Staff import for the POS closer.')
    data = json.dumps([refs[0].id, refs[0].employee_code, payload], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def require_independent_staff(closer_id, reviewer_id):
    if type(reviewer_id) is not int or reviewer_id <= 0:
        raise ValueError('Independent reviewer Staff link unavailable. Leave this close pending.')
    if type(closer_id) is not int or closer_id <= 0 or closer_id == reviewer_id:
        raise ValueError('An independent Staff reviewer is required.')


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
    key = proof['event']
    if 'close_identity' in proposal.payload:
        key = strict_key(proposal.payload)
        proof['binding'] = _binding(db, proposal.payload)
    if (proposal.source_event_id != proof['event'] or proposal.idempotency_key != key
            or proposal.source_revision != 1 or proposal.proposed_account_id != proof['account']
            or proposal.currency != 'PHP' or _money(proposal.amount) * 100 != proof['cents']):
        raise ValueError(INVALID)
    return {**proof, 'currency': _drawer(db, proof['account'])}


def is_strict(row):
    payload = json.loads(row.payload_json)
    return 'close_identity' in payload or (row.idempotency_key or '').startswith(UUID_PREFIX)


def guard_review(row):
    # Strict reject/retry are intentionally held; only the exact reference-only
    # accept path below has a separately scoped independent reviewer contract.
    if is_strict(row):
        require_independent_staff(None, None)


def _unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError('Duplicate reviewer mapping entry.')
        out[key] = value
    return out


def _positive_int(value):
    return type(value) is int and value > 0


def _reviewer_scope(db, reviewer, closer, account):
    unavailable = 'Independent reviewer Staff link unavailable. Leave this close pending.'
    if os.getenv('ACCOUNTING_POS_REGISTER_CLOSE_REVIEW_ENABLED') != 'true':
        raise ValueError(unavailable)
    current = db.query(User).filter_by(id=reviewer.id).populate_existing().with_for_update().one_or_none()
    if (not current or not current.is_active or current.must_change_password
            or current.role != 'owner' or current.username != reviewer.username):
        raise ValueError(unavailable)
    try:
        mappings = json.loads(os.getenv('ACCOUNTING_POS_REGISTER_CLOSE_REVIEWERS_JSON', '[]'),
                              object_pairs_hook=_unique_object)
        if not isinstance(mappings, list) or not mappings:
            raise ValueError
        fields = {'user_id', 'username', 'staff_id', 'reference_id', 'employee_code', 'drawer_ids'}
        seen_ids, seen_names, seen_staff, seen_refs, seen_codes = set(), set(), set(), set(), set()
        for mapping in mappings:
            if (not isinstance(mapping, dict) or set(mapping) != fields
                    or not all(_positive_int(mapping[k]) for k in ('user_id', 'staff_id', 'reference_id'))
                    or not all(isinstance(mapping[k], str) and mapping[k] and mapping[k] == mapping[k].strip()
                               for k in ('username', 'employee_code'))
                    or not isinstance(mapping['drawer_ids'], list) or not mapping['drawer_ids']
                    or not all(_positive_int(x) for x in mapping['drawer_ids'])
                    or len(set(mapping['drawer_ids'])) != len(mapping['drawer_ids'])):
                raise ValueError
            for value, seen in ((mapping['user_id'], seen_ids), (mapping['username'].casefold(), seen_names),
                                (mapping['staff_id'], seen_staff), (mapping['reference_id'], seen_refs),
                                (mapping['employee_code'].casefold(), seen_codes)):
                if value in seen:
                    raise ValueError
                seen.add(value)
        matching = [m for m in mappings if m['user_id'] == reviewer.id and m['username'] == reviewer.username
                    and account in m['drawer_ids']]
        if len(matching) != 1:
            raise ValueError
        m = matching[0]
        refs = db.query(ExternalEmployeeReference).filter_by(external_source='hidden_oasis_staff_payroll',
                    source_staff_id=str(m['staff_id'])).populate_existing().with_for_update().limit(2).all()
        if len(refs) != 1 or refs[0].id != m['reference_id'] or not refs[0].active or refs[0].employee_code != m['employee_code']:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError(unavailable) from None
    require_independent_staff(closer, m['staff_id'])
    return m


def _strict_intake(db, row, proof, reviewer):
    audits = db.query(AuditEvent).filter_by(entity_type='integration_review_item', entity_id=row.id,
        source_app='pos', correlation_id=row.source_event_id, action='intake_validated').all()
    if len(audits) != 1 or not audits[0].user_id or audits[0].user_id == reviewer.id:
        raise ValueError(INVALID)
    try:
        if json.loads(audits[0].after_json)['register_close'] != {**proof, 'currency': 'PHP'}:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError(INVALID) from None
    if (row.status != 'ready_for_review' or row.reviewed_at is not None or row.reviewed_by is not None
            or any(getattr(row, name) is not None for name in (
                'accepted_transaction_id', 'accepted_journal_entry_id', 'accepted_receivable_id',
                'accepted_payable_id', 'rejection_reason'))
            or db.query(AuditEvent).filter_by(entity_type='integration_review_item',
                entity_id=row.id, action='accepted').first() is not None):
        raise ValueError(INVALID)


def decision(db, row, request, reviewer, username):
    if (not reviewer or not reviewer.id or reviewer.username != username or not reviewer.is_active
            or reviewer.must_change_password or is_integration_username(username)):
        raise ValueError('A signed-in Accounting reviewer is required.')
    payload = json.loads(row.payload_json)
    proof = document(payload)
    strict = is_strict(row)
    key = strict_key(payload) if strict else proof['event']
    links = json.loads(row.proposed_links_json)
    if (not isinstance(links, dict) or links.get('target_type') != 'pos_register_reconciliation'
            or links.get('target_id') != proof['date'] + ':' + payload['shift_name']
            or links.get('transaction_date') != proof['date'] or links.get('shift_name') != payload['shift_name']
            or links.get('status') != 'counted' or _money(links.get('actual_counted')) * 100 != proof['cents']
            or row.source_event_id != proof['event'] or row.idempotency_key != key
            or row.financial_effect != 'reference_only' or row.source_revision != 1
            or row.currency != 'PHP' or row.proposed_account_id != proof['account']
            or _money(row.amount) * 100 != proof['cents'] or request.transaction_date != proof['date']
            or request.account_id not in (None, proof['account'])):
        raise ValueError(INVALID)
    _drawer(db, proof['account'])
    if strict:
        if (row.source_app != 'pos' or row.source_entity_type != KIND
                or row.correlation_id != row.source_event_id or row.source_entity_id is not None
                or json.loads(row.proposed_journal_json) not in ([], {})
                or any(getattr(request, name) is not None for name in (
                    'original_payment_id', 'original_payable_id', 'actual_amount_paid', 'payment_method', 'category'))):
            raise ValueError(INVALID)
        identity = payload['close_identity']
        mapping = _reviewer_scope(db, reviewer, identity['closer_staff_id'], proof['account'])
        proof['binding'] = _binding(db, payload)
        _strict_intake(db, row, proof, reviewer)
        proof.update(version=2, pos_event_uuid=identity['event_uuid'],
                     closer_staff_id=identity['closer_staff_id'], reviewer_staff_id=mapping['staff_id'],
                     reviewer_reference_id=mapping['reference_id'])
    return {**proof, 'role': reviewer.role}


def receipt(db, result):
    """Only server-recorded snapshots count. Do not resolve usernames against today's roles."""
    proof = document(result['payload'])
    strict = 'close_identity' in result['payload']
    if strict:
        proof['binding'] = _binding(db, result['payload'])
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
        if strict:
            identity = result['payload']['close_identity']
            evidence.update(version=2, pos_event_uuid=identity['event_uuid'],
                            closer_staff_id=identity['closer_staff_id'], independent_review='unavailable')
            if (result['status'] == 'accepted' and len(reviews) == 1 and result['reviewed_at']
                    and result['validation'].get('result') == 'reference_linked'
                    and result['validation'].get('target_type') == 'pos_register_reconciliation'
                    and result['validation'].get('target_id') == result['proposed_links']['target_id']
                    and all(result.get(k) is None for k in ('accepted_transaction_id', 'accepted_journal_entry_id',
                                                            'accepted_receivable_id', 'accepted_payable_id'))):
                review = reviews[0]
                decision_audit = json.loads(review.after_json)
                if (decision_audit.get('status') != 'accepted' or any(
                        k not in decision_audit or decision_audit[k] is not None for k in
                        ('accepted_transaction_id', 'accepted_journal_entry_id', 'accepted_receivable_id',
                         'accepted_payable_id'))):
                    return evidence
                snapshot = decision_audit['register_close']
                reviewer_staff = snapshot.get('reviewer_staff_id')
                reviewer_ref = snapshot.get('reviewer_reference_id')
                require_independent_staff(identity['closer_staff_id'], reviewer_staff)
                expected = {**proof, 'version': 2, 'pos_event_uuid': identity['event_uuid'],
                            'closer_staff_id': identity['closer_staff_id'], 'reviewer_staff_id': reviewer_staff,
                            'reviewer_reference_id': reviewer_ref, 'role': 'owner', 'reviewed_at': result['reviewed_at']}
                if (review.user_id and review.user_id != senders[0].user_id and review.username == result['reviewed_by']
                        and _positive_int(reviewer_ref) and snapshot == expected):
                    evidence.update(reviewer_staff_id=reviewer_staff, independent_review='verified',
                                    owner_review_recorded=True)
            return evidence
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
