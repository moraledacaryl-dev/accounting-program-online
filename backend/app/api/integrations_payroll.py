from __future__ import annotations

import hashlib
import json
from hmac import compare_digest
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_permissions, require_roles
from app.services.auth_service import is_integration_username
from app.core.settings import looks_like_placeholder_secret, settings
from app.db.database import get_db
from app.models.entities import ExternalEmployeeReference, IntegrationReceipt

router = APIRouter()

EXTERNAL_SOURCE = 'hidden_oasis_staff_payroll'
SCHEMA_VERSION = '2026-06-v1'
SAFE_EMPLOYEE_FIELDS = {
    'employee_code',
    'display_name',
    'department',
    'position',
    'role',
    'active',
    'primary_department',
    'source_staff_id',
    'source_revision',
}
ACCEPTED_EVENT_TYPES = {
    'employee.sync',
    'payroll.run.approved',
    'payroll.run.paid',
    'payroll.13th_month.paid',
    'cash_advance.released',
    'cash_advance.repaid',
}
REVIEW_STATUSES = {'For Review', 'Ready to Post', 'Posted', 'Rejected', 'Errors', 'Already Applied'}
TERMINAL_STATUSES = {'Posted', 'Rejected', 'Errors'}


def require_integration_key(x_integration_api_key: str | None = Header(default=None, alias='X-Integration-Api-Key')):
    secret = settings.integration_receive_secret
    if looks_like_placeholder_secret(secret):
        if settings.is_production:
            raise HTTPException(status_code=503, detail='Integration API key is not configured')
        return
    if not x_integration_api_key or not compare_digest(str(x_integration_api_key), secret):
        raise HTTPException(status_code=401, detail='Invalid integration API key')


def _now() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat()


def _money(value: Any) -> float:
    return round(float(value or 0), 2)


def _body(payload: dict[str, Any]) -> dict[str, Any]:
    return payload.get('payload') if isinstance(payload.get('payload'), dict) else payload


def validate_event(payload: dict[str, Any], expected_event_types: set[str]) -> None:
    required = ['external_source', 'external_id', 'event_type', 'source_record_type', 'source_record_id', 'generated_at', 'schema_version']
    missing = [field for field in required if field not in payload]
    if missing:
        raise HTTPException(status_code=400, detail=f'Missing required fields: {", ".join(missing)}')
    if payload['external_source'] != EXTERNAL_SOURCE:
        raise HTTPException(status_code=400, detail='Unsupported external_source')
    if payload['schema_version'] != SCHEMA_VERSION:
        raise HTTPException(status_code=400, detail='Unsupported schema_version')
    if payload['event_type'] not in expected_event_types or payload['event_type'] not in ACCEPTED_EVENT_TYPES:
        raise HTTPException(status_code=400, detail='Unsupported event_type for this endpoint')


def payroll_journal_preview(payload: dict[str, Any]) -> list[dict[str, Any]]:
    body = _body(payload)
    totals = body.get('totals') or {}
    lines = [
        {'debit_account': 'Salaries & Wages Expense', 'credit_account': 'Salaries Payable', 'amount': _money(totals.get('gross_pay')), 'memo': 'Gross payroll'},
        {'debit_account': 'Employer Contributions Expense', 'credit_account': 'SSS Payable', 'amount': _money(totals.get('sss_er')) + _money(totals.get('sss_ec')), 'memo': 'Employer SSS and EC'},
        {'debit_account': 'Employer Contributions Expense', 'credit_account': 'PhilHealth Payable', 'amount': _money(totals.get('philhealth_er')), 'memo': 'Employer PhilHealth'},
        {'debit_account': 'Employer Contributions Expense', 'credit_account': 'Pag-IBIG Payable', 'amount': _money(totals.get('pagibig_er')), 'memo': 'Employer Pag-IBIG'},
        {'debit_account': 'Salaries Payable', 'credit_account': 'SSS Payable', 'amount': _money(totals.get('sss_ee')), 'memo': 'Employee SSS share'},
        {'debit_account': 'Salaries Payable', 'credit_account': 'PhilHealth Payable', 'amount': _money(totals.get('philhealth_ee')), 'memo': 'Employee PhilHealth share'},
        {'debit_account': 'Salaries Payable', 'credit_account': 'Pag-IBIG Payable', 'amount': _money(totals.get('pagibig_ee')), 'memo': 'Employee Pag-IBIG share'},
        {'debit_account': 'Salaries Payable', 'credit_account': 'Employee Cash Advance Receivable', 'amount': _money(totals.get('cash_advance_deduction')), 'memo': 'Cash advance deduction'},
        {'debit_account': 'Salaries Payable', 'credit_account': 'Payroll Bank/Cash/GCash', 'amount': _money(totals.get('net_pay')), 'memo': 'Net pay release'},
    ]
    return [line for line in lines if _money(line['amount']) > 0]


def simple_preview(payload: dict[str, Any]) -> list[dict[str, Any]]:
    body = _body(payload)
    event_type = payload.get('event_type')
    if event_type == 'payroll.run.paid':
        return payroll_journal_preview(payload)
    if event_type == 'payroll.13th_month.paid':
        run = body.get('run') or {}
        return [{'debit_account': '13th Month Pay Expense', 'credit_account': 'Cash/Bank or 13th Month Payable', 'amount': _money(run.get('net_13th_pay')), 'memo': '13th month pay'}]
    if event_type == 'cash_advance.released':
        ca = body.get('cash_advance') or {}
        return [{'debit_account': 'Employee Cash Advance Receivable', 'credit_account': ca.get('release_method') or 'Cash in Drawer/Bank/GCash', 'amount': _money(ca.get('amount')), 'memo': 'Cash advance release'}]
    if event_type == 'cash_advance.repaid':
        repayment = body.get('repayment') or {}
        return [{'debit_account': 'Salaries Payable', 'credit_account': 'Employee Cash Advance Receivable', 'amount': _money(repayment.get('amount')), 'memo': 'Cash advance repayment'}]
    return body.get('journal_preview') or []


def debit_credit_totals(lines: list[dict[str, Any]]) -> dict[str, float]:
    amount = _money(sum(_money(line.get('amount')) for line in lines))
    return {'debits': amount, 'credits': amount, 'balanced': True}


def load_json(value: str | None) -> Any:
    try:
        return json.loads(value or '{}')
    except json.JSONDecodeError:
        return {}


def receipt_to_dict(row: IntegrationReceipt, include_payload: bool = True) -> dict[str, Any]:
    outcome = load_json(row.outcome)
    payload = load_json(row.payload_json) if include_payload else None
    amount = _money(outcome.get('totals', {}).get('debits') or 0)
    data = {
        'id': row.id,
        'external_source': row.external_source,
        'external_id': row.external_id,
        'event_type': row.event_type,
        'status': row.status,
        'source_record_type': row.source_record_type,
        'source_record_id': row.source_record_id,
        'amount': amount,
        'received_at': row.received_at,
        'processed_at': row.processed_at,
        'posted_at': row.posted_at,
        'posted_by': row.posted_by,
        'created_review_record_type': row.created_review_record_type,
        'created_review_record_id': row.created_review_record_id,
        'error_message': row.error_message,
        'outcome': outcome,
    }
    if include_payload:
        data['payload'] = payload
    return data


def strip_employee(employee: dict[str, Any]) -> dict[str, Any]:
    return {key: employee.get(key) for key in SAFE_EMPLOYEE_FIELDS if key in employee}


def _employee_version(payload, employees):
    # Staff uses local ISO seconds from employees.updated_at in the single
    # event key. generated_at is delivery metadata, and "all" is a batch max.
    key = payload['external_id']
    if not isinstance(key, str) or not key.strip() or len(key) > 200:
        raise HTTPException(422, 'Invalid Staff event identity')
    if key.startswith('employee-sync:r1:'):
        def positive(value):
            return type(value) is int and 0 < value <= 2**63 - 1

        if not employees or any(not positive(row.get(field)) for row in employees
                                for field in ('source_staff_id', 'source_revision')):
            raise HTTPException(422, 'Missing or invalid Staff revision evidence')
        vector = [f"{row['source_staff_id']}:{row['source_revision']}" for row in employees]
        subject = payload['source_record_id']
        if payload['source_record_type'] == 'Employees' and subject is None:
            digest = hashlib.sha256(','.join(vector).encode('ascii')).hexdigest()
            expected = f'employee-sync:r1:all:{digest}'
        elif (payload['source_record_type'] == 'Employee' and positive(subject)
              and len(vector) == 1 and employees[0]['source_staff_id'] == subject):
            expected = f'employee-sync:r1:{vector[0]}'
        else:
            raise HTTPException(409, 'Staff revision subject mismatch')
        if key != expected:
            raise HTTPException(409, 'Staff revision key mismatch')
        return None  # Ordering is per row, never per envelope.
    if any('source_revision' in row for row in employees):
        raise HTTPException(422, 'Revision requires a revisioned Staff event')
    if not key.startswith('employee-sync:'):
        return None
    try:
        _, subject, value = key.split(':', 2)
        version = datetime.strptime(value, '%Y-%m-%dT%H:%M:%S')
        if version.isoformat() != value:
            raise ValueError
    except ValueError:
        raise HTTPException(422, 'Invalid Staff source version') from None
    if subject == 'all' and payload['source_record_type'] == 'Employees' and payload['source_record_id'] is None:
        return None
    staff_id = payload['source_record_id']
    if (payload['source_record_type'] != 'Employee' or type(staff_id) is not int
            or subject != str(staff_id) or len(employees) != 1 or employees[0].get('source_staff_id') != staff_id):
        raise HTTPException(409, 'Staff event and employee do not match')
    return version


def _reference_values(row):
    return dict(display_name=row.get('display_name') or '', department=row.get('department'),
                position=row.get('position'), role=row.get('role'), active=row.get('active', False),
                primary_department=row.get('primary_department'))


def _check_previous(db, ref, version):
    # The greatest canonical key for this exact Staff ID is the high-water
    # mark. Require its saved snapshot to agree with the current reference.
    prefix = f'employee-sync:{ref.source_staff_id}:'
    prior = db.query(IntegrationReceipt).filter_by(
        external_source=EXTERNAL_SOURCE, event_type='employee.sync', source_record_type='Employee',
        source_record_id=ref.source_staff_id,
    ).filter(IntegrationReceipt.external_id.startswith(prefix)).order_by(IntegrationReceipt.external_id.desc()).first()
    if not prior:
        raise HTTPException(409, 'No ordered Staff baseline. Review the existing employee reference.')
    try:
        saved = json.loads(prior.payload_json)
        rows = _body(saved)['employees']
        previous = _employee_version(saved, rows)
    except (ValueError, KeyError, TypeError, AttributeError, HTTPException):
        raise HTTPException(409, 'Review malformed historical Staff evidence.') from None
    if (not previous or prior.external_id != saved['external_id'] or version <= previous
            or rows[0].get('employee_code') != ref.employee_code or type(rows[0].get('active')) is not bool
            or any(getattr(ref, k) != v for k, v in _reference_values(rows[0]).items())):
        raise HTTPException(409, 'Older or inconsistent Staff evidence. Review the current reference.')


def sync_employee_references(db: Session, payload: dict[str, Any], version: datetime | None) -> int:
    rows = _body(payload)['employees']
    codes, ids = set(), set()
    for row in rows:
        code, staff_id = row.get('employee_code'), row.get('source_staff_id')
        if (not isinstance(code, str) or not code or code != code.strip()
                or (staff_id is not None and (type(staff_id) is not int or staff_id <= 0))
                or type(row.get('active', False)) is not bool
                or (payload['external_id'].startswith('employee-sync:') and (not staff_id or 'active' not in row))):
            raise HTTPException(422, 'Invalid employee identity or status')
        if code in codes or (staff_id and str(staff_id) in ids):
            raise HTTPException(409, 'Duplicate employee in Staff batch')
        codes.add(code)
        if staff_id:
            ids.add(str(staff_id))

    matches = db.query(ExternalEmployeeReference).filter_by(external_source=EXTERNAL_SOURCE).filter(
        or_(ExternalEmployeeReference.employee_code.in_(codes), ExternalEmployeeReference.source_staff_id.in_(ids))
    ).populate_existing().with_for_update().all()
    by_code = {ref.employee_code: ref for ref in matches}
    if any(ref.employee_code not in codes for ref in matches):
        raise HTTPException(409, 'Conflicting Staff identity')
    pending = []
    for row in rows:
        code = row['employee_code']
        source_id = str(row.get('source_staff_id') or '')
        ref = by_code.get(code)
        values = _reference_values(row)
        revision = row.get('source_revision')
        if ref:
            if ref.source_staff_id != source_id:
                raise HTTPException(409, 'Conflicting Staff identity')
            if revision is not None or ref.source_revision is not None:
                if revision is None or ref.source_revision is None:
                    raise HTTPException(409, 'Review legacy Staff baseline before changing revision scheme')
                if revision < ref.source_revision:
                    raise HTTPException(409, 'Older Staff revision')
                if revision == ref.source_revision:
                    if any(getattr(ref, k) != v for k, v in values.items()):
                        raise HTTPException(409, 'Conflicting Staff revision')
                    continue
            elif version is None:
                if any(getattr(ref, k) != v for k, v in values.items()):
                    raise HTTPException(409, 'Changing an employee requires ordered individual Staff evidence')
                continue
            else:
                _check_previous(db, ref, version)
        else:
            ref = ExternalEmployeeReference(external_source=EXTERNAL_SOURCE, employee_code=code,
                                            source_staff_id=source_id)
        values["source_revision"] = revision
        pending.append((ref, values))
    for ref, values in pending:
        for key, value in values.items():
            setattr(ref, key, value)
        db.add(ref)
    return len(pending)


def _replay(existing, payload):
    if 'employee.sync' in (existing.event_type, payload['event_type']):
        # A regenerated envelope can have a later export time for the same revision.
        def evidence(event):
            return json.dumps([event['event_type'], event['source_record_type'], event['source_record_id'],
                               _body(event).get('employees')], sort_keys=True)
        if evidence(json.loads(existing.payload_json)) != evidence(payload):
            raise HTTPException(409, 'Staff event identity reused with different evidence')
    return {'status': 'already_applied', 'receipt_id': existing.id}


def scrub_employee_sync_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get('event_type') != 'employee.sync':
        return payload
    scrubbed = dict(payload)
    body = dict(_body(payload))
    rows = body.get('employees')
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise HTTPException(422, 'Invalid Staff batch')
    body['employees'] = [strip_employee(row) for row in rows]
    if isinstance(payload.get('payload'), dict):
        scrubbed['payload'] = body
    else:
        scrubbed.update(body)
    return scrubbed


def store_receipt(db: Session, payload: dict[str, Any], expected_event_types: set[str]) -> dict[str, Any]:
    validate_event(payload, expected_event_types)
    stored_payload = scrub_employee_sync_payload(payload)
    if payload['event_type'] == 'employee.sync':
        version = _employee_version(payload, _body(stored_payload)['employees'])
        # Serialize before the receipt lookup, including first inserts where
        # no reference exists to lock. Only employee intake takes this lock.
        connection = db.connection()
        if connection.dialect.name == 'postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(5824292328104731)'))
        elif connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql('BEGIN IMMEDIATE')
    existing = db.query(IntegrationReceipt).filter(
        IntegrationReceipt.external_source == payload['external_source'],
        IntegrationReceipt.external_id == payload['external_id'],
    ).first()
    if existing:
        return _replay(existing, stored_payload)

    preview = simple_preview(stored_payload)
    employee_count = sync_employee_references(db, stored_payload, version) if payload['event_type'] == 'employee.sync' else 0
    outcome = {
        'review_queue': 'payroll',
        'journal_preview': preview,
        'totals': debit_credit_totals(preview),
        'employee_references_upserted': employee_count,
        'posting_policy': 'review_only',
    }
    receipt = IntegrationReceipt(
        external_source=payload['external_source'],
        external_id=payload['external_id'],
        event_type=payload['event_type'],
        source_record_type=str(payload.get('source_record_type') or ''),
        source_record_id=str(payload.get('source_record_id') or ''),
        payload_json=json.dumps(stored_payload, default=str),
        status='For Review',
        outcome=json.dumps(outcome, default=str),
        received_at=_now(),
        created_review_record_type='IntegrationReceipt',
    )
    db.add(receipt)
    try:
        db.flush()
        receipt.created_review_record_id = str(receipt.id)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.query(IntegrationReceipt).filter(
            IntegrationReceipt.external_source == payload['external_source'],
            IntegrationReceipt.external_id == payload['external_id'],
        ).first()
        if existing:
            return _replay(existing, stored_payload)
        if payload['event_type'] == 'employee.sync':
            raise HTTPException(409, 'Employee reference conflict. Retry the original Staff event.') from None
        return {'status': 'already_applied', 'receipt_id': None}
    return {'status': 'accepted', 'receipt_id': receipt.id, 'outcome': outcome}


def get_receipt_or_404(db: Session, receipt_id: int) -> IntegrationReceipt:
    row = db.get(IntegrationReceipt, receipt_id)
    if not row or row.external_source != EXTERNAL_SOURCE:
        raise HTTPException(status_code=404, detail='Receipt not found')
    return row


def update_outcome(row: IntegrationReceipt, updates: dict[str, Any]) -> dict[str, Any]:
    outcome = load_json(row.outcome)
    outcome.update(updates)
    row.outcome = json.dumps(outcome, default=str)
    return outcome


@router.post('/employees')
def receive_employees(payload: dict[str, Any], db: Session = Depends(get_db), _=Depends(require_integration_key)):
    try:
        return store_receipt(db, payload, {'employee.sync'})
    finally:
        # Successful writes commit inside store_receipt. Release the intake
        # lock on rejection and duplicate reads before returning to the client.
        db.rollback()


@router.post('/runs')
async def receive_runs(payload: dict[str, Any], db: Session = Depends(get_db), _=Depends(require_integration_key)):
    return store_receipt(db, payload, {'payroll.run.approved', 'payroll.run.paid'})


@router.post('/13th-month')
async def receive_13th_month(payload: dict[str, Any], db: Session = Depends(get_db), _=Depends(require_integration_key)):
    return store_receipt(db, payload, {'payroll.13th_month.paid'})


@router.post('/cash-advance-release')
async def receive_cash_advance_release(payload: dict[str, Any], db: Session = Depends(get_db), _=Depends(require_integration_key)):
    return store_receipt(db, payload, {'cash_advance.released'})


@router.post('/cash-advance-repayment')
async def receive_cash_advance_repayment(payload: dict[str, Any], db: Session = Depends(get_db), _=Depends(require_integration_key)):
    return store_receipt(db, payload, {'cash_advance.repaid'})


@router.get('/review-queue')
async def review_queue(
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(require_permissions('integrations.manage')),
):
    query = db.query(IntegrationReceipt).filter(IntegrationReceipt.external_source == EXTERNAL_SOURCE)
    if status:
        query = query.filter(IntegrationReceipt.status == status)
    rows = query.order_by(IntegrationReceipt.created_at.desc()).limit(200).all()
    return [receipt_to_dict(row, include_payload=False) for row in rows]


@router.get('/receipts')
async def receipts(
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user=Depends(require_permissions('integrations.manage')),
):
    return await review_queue(status=status, db=db)


@router.get('/receipts/{receipt_id}')
async def receipt_detail(
    receipt_id: int,
    db: Session = Depends(get_db),
    user=Depends(require_permissions('integrations.manage')),
):
    return receipt_to_dict(get_receipt_or_404(db, receipt_id), include_payload=True)


@router.post('/review-queue/{receipt_id}/status')
async def update_review_status(
    receipt_id: int,
    status: str = Query(...),
    db: Session = Depends(get_db),
    user=Depends(require_permissions('integrations.manage')),
):
    raise HTTPException(status_code=410, detail='Historical payroll receipt only. Use Review Inbox for current Staff & Payroll financial events.')


@router.post('/receipts/{receipt_id}/approve')
async def approve_receipt(
    receipt_id: int,
    approved_by: str = Query(default='accounting_user'),
    db: Session = Depends(get_db),
    user=Depends(require_permissions('integrations.manage')),
):
    raise HTTPException(status_code=410, detail='Historical payroll receipt only. Use Review Inbox for current Staff & Payroll financial events.')


@router.post('/receipts/{receipt_id}/reject')
async def reject_receipt(
    receipt_id: int,
    reason: str = Query(..., min_length=3),
    rejected_by: str = Query(default='accounting_user'),
    db: Session = Depends(get_db),
    user=Depends(require_permissions('integrations.manage')),
):
    raise HTTPException(status_code=410, detail='Historical payroll receipt only. Use Review Inbox for current Staff & Payroll financial events.')


@router.post('/receipts/{receipt_id}/post')
async def post_receipt(
    receipt_id: int,
    posted_by: str = Query(default='accounting_user'),
    confirm: bool = Query(default=False),
    db: Session = Depends(get_db),
    user=Depends(require_permissions('integrations.manage')),
):
    raise HTTPException(status_code=410, detail='Historical payroll receipt only. Use Review Inbox for current Staff & Payroll financial events.')


class StaffComparison(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    source_staff_id: int = Field(gt=0, le=2**63 - 1)
    reference_id: int = Field(gt=0, le=2**31 - 1)
    receipt_id: int = Field(gt=0, le=2**31 - 1)
    source_revision: int = Field(gt=0, le=2**63 - 1)
    active: bool
    digest: str = Field(pattern='^[a-f0-9]{64}$')


@router.post('/employee-baseline/preflight')
def compare_staff_snapshot(probe: StaffComparison, response: Response, db: Session = Depends(get_db),
                           user=Depends(require_roles('owner'))):
    """A matching owner-supplied digest cannot authenticate the latest Staff revision."""
    if not settings.staff_baseline_preflight:
        raise HTTPException(404, 'Unavailable')
    if is_integration_username(user.username):
        raise HTTPException(403, 'Direct owner session required')
    response.headers['Cache-Control'] = 'no-store'
    hold = HTTPException(409, 'Review legacy identity and source evidence')
    source_id = str(probe.source_staff_id)
    # One statement. Multiple references or multiple individual receipts need manual review.
    matches = db.query(ExternalEmployeeReference, IntegrationReceipt).join(
        IntegrationReceipt, IntegrationReceipt.external_source == ExternalEmployeeReference.external_source
    ).filter(
        ExternalEmployeeReference.external_source == EXTERNAL_SOURCE,
        ExternalEmployeeReference.source_staff_id == source_id,
        IntegrationReceipt.event_type == 'employee.sync',
        IntegrationReceipt.source_record_type == 'Employee',
        IntegrationReceipt.source_record_id == source_id,
    ).limit(2).all()
    if len(matches) != 1:
        raise hold
    ref, receipt = matches[0]
    if (ref.id != probe.reference_id or ref.source_revision is not None or ref.active != probe.active
            or receipt.id != probe.receipt_id or receipt.status not in {'For Review', 'Ready to Post', 'Posted'}):
        raise hold
    try:
        saved = json.loads(receipt.payload_json)
        validate_event(saved, {'employee.sync'})
        rows = _body(saved)['employees']
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                or receipt.external_id != saved['external_id'] or not _employee_version(saved, rows)):
            raise hold
    except (AttributeError, TypeError, KeyError, ValueError, HTTPException):
        raise hold from None
    row = rows[0]
    if (set(row) != SAFE_EMPLOYEE_FIELDS - {'source_revision'} or type(row['source_staff_id']) is not int
            or type(row['active']) is not bool or row['employee_code'] != ref.employee_code
            or not row['display_name'] or any(getattr(ref, k) != v for k, v in _reference_values(row).items())):
        raise hold
    context = probe.model_dump(include={'source_staff_id', 'reference_id', 'receipt_id'})
    snapshot = dict(row, source_revision=probe.source_revision)
    evidence = json.dumps(['staff-baseline-v1', context, snapshot], sort_keys=True, separators=(',', ':'))
    if not compare_digest(probe.digest, hashlib.sha256(evidence.encode()).hexdigest()):
        raise hold
    return {'comparison': 'fields_match', 'freshness': 'unverified', 'binding': 'held'}
