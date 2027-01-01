from hmac import compare_digest

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import require_any_permissions, require_permissions
from app.core.settings import looks_like_placeholder_secret, settings
from app.db.database import get_db
from app.schemas.integration_review import IntegrationReviewCreate, IntegrationReviewDecision, IntegrationReviewRetry
from app.services.integration_review_service import (
    _serialize,
    accept_item,
    create_review_item,
    get_item,
    list_review_items,
    paginated_review_items,
    reject_item,
    retry_item,
    summary,
)
from app.services.inventory_integration_adapter import normalize_inventory_review_payload
from app.services.expected_delivery_reference import is_delivery_payload, is_delivery_row, event_type, loads, COD_PAYMENT, COD_RECEIVED, STAFF_PURCHASE
from app.api import deps
from app.services.inventory_journal_proof import inventory_journal_proof
from app.services.pos_manual_room_posting_assertion import KIND as MANUAL_POSTING_KIND
from app.services.integration_linkage_audit_service import accepted_linkage_audit

router = APIRouter()


def require_service_integration_key(
    x_integration_api_key: str | None = Header(default=None, alias='X-Integration-Api-Key'),
):
    """Authenticate durable producer workers without creating interactive user sessions."""
    secret = settings.integration_receive_secret
    dedicated = (settings.accounting_staff_purchase_key or '').strip()
    # A dedicated staff-purchase key cannot authenticate a general intake or
    # general service-status call, even in legacy development configuration.
    if dedicated and dedicated != secret and x_integration_api_key and compare_digest(str(x_integration_api_key).encode(), dedicated.encode()):
        raise HTTPException(status_code=401, detail='Invalid integration API key')
    if looks_like_placeholder_secret(secret):
        if settings.is_production:
            raise HTTPException(status_code=503, detail='Integration API key is not configured')
        return True
    if not x_integration_api_key or not compare_digest(str(x_integration_api_key), secret):
        raise HTTPException(status_code=401, detail='Invalid integration API key')
    return True


def require_staff_purchase_integration_key(
    x_staff_purchase_api_key: str | None = Header(default=None, alias='X-Staff-Purchase-Api-Key'),
):
    secret = (settings.accounting_staff_purchase_key or '').strip()
    general = settings.integration_receive_secret
    if len(secret) < 32 or looks_like_placeholder_secret(secret) or (general and compare_digest(secret.encode(),general.encode())):
        raise HTTPException(status_code=503, detail='Staff-purchase intake credential not independently configured')
    if not x_staff_purchase_api_key or not compare_digest(str(x_staff_purchase_api_key).encode(),secret.encode()):
        raise HTTPException(status_code=401, detail='Invalid staff-purchase integration key')
    return True


def _private_delivery_access(db,user):
    return getattr(user,'role',None) in {'owner','admin'} or bool({'integrations.manage','*'} & deps.get_user_permission_keys(db,user))


def _require_delivery_access(db,user,item_id):
    row=get_item(db,item_id)
    if (is_delivery_row(row) or row.source_app == 'staff' or row.source_entity_type == MANUAL_POSTING_KIND) and not _private_delivery_access(db,user):
        raise HTTPException(404,'Review item not found.')
    return row


def _create(payload: IntegrationReviewCreate, db: Session):
    try:
        payload = normalize_inventory_review_payload(db, payload)
        return create_review_item(db, payload)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc


@router.post('/intake')
def intake(
    payload: IntegrationReviewCreate,
    db: Session = Depends(get_db),
    user=Depends(require_any_permissions('integrations.manage', 'integrations.sync')),
):
    """Interactive/manual intake retained for authorized Accounting users."""
    if is_delivery_payload(payload):
        raise HTTPException(403,'Expected-delivery evidence must arrive from Inventory service intake.')
    return _create(payload, db)


@router.post('/service-intake')
def service_intake(
    payload: IntegrationReviewCreate,
    db: Session = Depends(get_db),
    _service=Depends(require_service_integration_key),
):
    """Canonical machine-to-machine endpoint for existing shared-source contracts."""
    if payload.source_entity_type == 'staff_supply_purchase' or event_type(payload.payload) == STAFF_PURCHASE:
        raise HTTPException(status_code=403, detail='Staff-purchase approval requires dedicated scoped intake')
    return _create(payload, db)


@router.post('/service-intake/staff-purchases')
def staff_purchase_service_intake(
    payload: IntegrationReviewCreate,
    db: Session = Depends(get_db),
    _service=Depends(require_staff_purchase_integration_key),
):
    """The dedicated Operations credential may submit only owner-approved reference evidence."""
    if (payload.source_app != 'operations'
        or payload.source_entity_type != 'staff_supply_purchase'
        or event_type(payload.payload) != STAFF_PURCHASE
        or payload.financial_effect != 'reference_only'
        or payload.amount != 0
        or payload.proposed_account_id is not None
        or payload.proposed_journal is not None):
        raise HTTPException(status_code=403, detail='Event outside authorized staff-purchase reference scope')
    result = _create(payload, db)
    # Transport acknowledgement only; never reveal Accounting-side reviewed
    # payment details or other private ledger metadata to the producer worker.
    return {key: result.get(key) for key in ('id', 'status', 'source_event_id', 'idempotency_key')}


@router.get('/service-status')
def inventory_service_status(
    source_event_id: str = Query(..., min_length=1, max_length=180),
    db: Session = Depends(get_db),
    _service=Depends(require_service_integration_key),
):
    """Authenticated read-only source-event lookup; never post/accept journals."""
    result = inventory_journal_proof(db, source_event_id)
    if result is None:
        raise HTTPException(status_code=404, detail='Inventory source event not found')
    return result


@router.get('')
def list_items(
    status: str | None = None,
    source_app: str | None = None,
    financial_effect: str | None = None,
    q: str | None = None,
    limit: int = Query(200, ge=1, le=1000),
    db: Session = Depends(get_db),
    user=Depends(require_any_permissions('review_inbox.view', 'integrations.view', 'approvals.view')),
):
    return list_review_items(
        db,
        status=status,
        source_app=source_app,
        financial_effect=financial_effect,
        q=q,
        limit=limit, include_private_deliveries=_private_delivery_access(db,user),
    )


@router.get('/page')
def list_items_page(
    status: str | None = None,
    source_app: str | None = None,
    financial_effect: str | None = None,
    q: str | None = Query(default=None, max_length=200),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    db: Session = Depends(get_db),
    user=Depends(require_any_permissions('review_inbox.view', 'integrations.view', 'approvals.view')),
):
    """Read-only stable page of actionable/review history, with full filtered total."""
    return paginated_review_items(
        db, status=status, source_app=source_app, financial_effect=financial_effect,
        q=q, page=page, page_size=page_size, include_private_deliveries=_private_delivery_access(db,user),
    )


@router.get('/summary')
def get_summary(
    db: Session = Depends(get_db),
    user=Depends(require_any_permissions('review_inbox.view', 'integrations.view', 'approvals.view')),
):
    return summary(db,include_private_deliveries=_private_delivery_access(db,user))


@router.get('/accepted-linkage-audit')
def get_accepted_linkage_audit(
    source_app: str | None = Query(default=None, max_length=80),
    finding_limit: int = Query(default=40, ge=0, le=100),
    db: Session = Depends(get_db),
    user=Depends(require_any_permissions('integrations.view', 'approvals.view')),
):
    """Read-only accepted Accounting record linkage diagnostics; no source polling."""
    return accepted_linkage_audit(db, source_app=source_app, finding_limit=finding_limit, include_private_deliveries=_private_delivery_access(db,user))


@router.get('/{item_id}')
def detail(
    item_id: int,
    db: Session = Depends(get_db),
    user=Depends(require_any_permissions('review_inbox.view', 'integrations.view', 'approvals.view')),
):
    try:
        return _serialize(_require_delivery_access(db,user,item_id),db)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post('/{item_id}/accept')
def accept(
    item_id: int,
    payload: IntegrationReviewDecision,
    db: Session = Depends(get_db),
    user=Depends(require_permissions('review_inbox.act')),
):
    try:
        row=_require_delivery_access(db,user,item_id)
        if is_delivery_row(row) and event_type(loads(row.payload_json)) in {COD_PAYMENT,COD_RECEIVED,STAFF_PURCHASE} and getattr(user,'role',None) not in {'owner','admin'}:
            raise HTTPException(403,'Owner authorization is required for COD or staff-purchase accounting reconciliation.')
        return accept_item(db, item_id, payload, getattr(user, 'username', None), reviewer=user)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc


@router.post('/{item_id}/reject')
def reject(
    item_id: int,
    payload: IntegrationReviewDecision,
    db: Session = Depends(get_db),
    user=Depends(require_permissions('review_inbox.act')),
):
    try:
        _require_delivery_access(db,user,item_id)
        return reject_item(db, item_id, payload.reason, getattr(user, 'username', None))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc


@router.post('/{item_id}/retry')
def retry(
    item_id: int,
    payload: IntegrationReviewRetry,
    db: Session = Depends(get_db),
    user=Depends(require_permissions('integrations.manage')),
):
    try:
        _require_delivery_access(db,user,item_id)
        return retry_item(db, item_id, getattr(user, 'username', None))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
