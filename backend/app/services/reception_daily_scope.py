"""Independent Reception daily-workflow scope and review policy.

Not wired to any financial route. A durable, server-attributed observation
binding is required before using this policy to approve or post anything.
"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import json
import os
import re

from fastapi import HTTPException
from sqlalchemy import select

from app.models.entities import ExternalEmployeeReference, FinancialAccount, User
from app.services.auth_service import is_integration_username

STAFF_SOURCE = "hidden_oasis_staff_payroll"


def _unavailable():
    return HTTPException(503, "Reception daily-workflow scope unavailable.")


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", value):
        raise _unavailable()
    number = int(value)
    if number > 2147483647:
        raise _unavailable()
    return number


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate scope key")
        result[key] = value
    return result


@dataclass(frozen=True)
class DailyScope:
    drawer_id: int
    drawer_code: str
    staff_links: tuple[tuple[int, str], ...]
    reviewer_ids: frozenset[int]


def configuration():
    """Return an explicitly enabled, exact scope; no default account/users."""
    if os.getenv("ACCOUNTING_RECEPTION_DAILY_SCOPE_ENABLED", "").lower() != "true":
        return None
    try:
        drawer_id = _identifier(os.getenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID"))
        drawer_code = os.getenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", drawer_code):
            raise _unavailable()
        raw_links = os.getenv("ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON", "")
        raw_reviewers = os.getenv("ACCOUNTING_RECEPTION_DAILY_REVIEWER_IDS_JSON", "")
        if not 1 <= len(raw_links) <= 4096 or not 1 <= len(raw_reviewers) <= 1024:
            raise _unavailable()
        links = json.loads(raw_links, object_pairs_hook=_unique_pairs)
        reviewers = json.loads(raw_reviewers, object_pairs_hook=_unique_pairs)
        if not isinstance(links, dict) or not 1 <= len(links) <= 30:
            raise _unavailable()
        if not isinstance(reviewers, list) or not 1 <= len(reviewers) <= 10:
            raise _unavailable()
        mapped = tuple((_identifier(k), str(_identifier(v))) for k, v in links.items())
        ids = [_identifier(v) for v in reviewers]
        if len(set(ids)) != len(ids) or len({sid for _, sid in mapped}) != len(mapped):
            raise _unavailable()
        if set(ids) & {uid for uid, _ in mapped}:
            raise _unavailable()
        return DailyScope(drawer_id, drawer_code, mapped, frozenset(ids))
    except (ValueError, TypeError, OverflowError):
        raise _unavailable() from None


def require_scope(db):
    scope = configuration()
    if scope is None:
        raise HTTPException(404, "Reception daily workflow unavailable.")
    # Reuse the same exact Accounting drawer identity as its live read source.
    row = db.execute(select(
        FinancialAccount.id, FinancialAccount.code, FinancialAccount.account_type,
        FinancialAccount.currency, FinancialAccount.is_active,
        FinancialAccount.requires_daily_reconciliation,
        FinancialAccount.requires_physical_count,
    ).where(FinancialAccount.id == scope.drawer_id)).one_or_none()
    if not row or (row.code, row.account_type, row.currency) != (scope.drawer_code, "cash_drawer", "PHP"):
        raise _unavailable()
    if not row.is_active or not row.requires_daily_reconciliation or not row.requires_physical_count:
        raise _unavailable()
    return scope


def _account(db, user_id):
    # Intentionally load only identity/status facts, not credential material.
    row = db.execute(select(User.id, User.username, User.role, User.is_active, User.must_change_password)
                     .where(User.id == user_id)).one_or_none()
    if not row or not row.is_active or row.must_change_password or is_integration_username(row.username):
        raise HTTPException(403, "Reception daily-workflow account not eligible.")
    return row


def _is_front_desk(value):
    return re.sub(r"[^a-z]", "", (value or "").lower()) in {"frontdesk", "reception"}


def staff_actor(db, scope, authenticated_user_id):
    row = _account(db, authenticated_user_id)
    staff_id = dict(scope.staff_links).get(row.id)
    if not staff_id or row.role in {"owner", "admin"}:
        raise HTTPException(403, "Reception staff access not granted.")
    refs = db.execute(select(
        ExternalEmployeeReference.source_staff_id, ExternalEmployeeReference.active,
        ExternalEmployeeReference.department, ExternalEmployeeReference.primary_department,
    ).where(
        ExternalEmployeeReference.external_source == STAFF_SOURCE,
        ExternalEmployeeReference.source_staff_id == staff_id,
    )).all()
    if len(refs) != 1 or not refs[0].active:
        raise HTTPException(403, "Canonical Reception Staff identity not verified.")
    ref = refs[0]
    departments = [d for d in (ref.department, ref.primary_department) if d and d.strip()]
    if not departments or not all(_is_front_desk(d) for d in departments):
        raise HTTPException(403, "Canonical Reception Staff department not verified.")
    return staff_id


def reviewer_actor(db, scope, authenticated_user_id):
    row = _account(db, authenticated_user_id)
    # Owner-only initially. Other reviewers require separate explicit policy.
    if row.id not in scope.reviewer_ids or row.role != "owner":
        raise HTTPException(403, "Independent Reception reviewer not granted.")
    return row.id


@dataclass(frozen=True)
class RecordedCountEvidence:
    """Load from durable server-side evidence, never a caller-supplied body."""
    count_actor_id: int
    canonical_staff_id: str
    drawer_id: int
    shift_session_id: int
    business_date: date
    evidence_revision: int
    expected_php: Decimal
    actual_php: Decimal


def _amount(value):
    if not isinstance(value, Decimal) or not value.is_finite() or abs(value) > Decimal("999999999"):
        raise _unavailable()
    try:
        if value.quantize(Decimal("0.0001")) != value:
            raise _unavailable()
    except InvalidOperation:
        raise _unavailable() from None
    return value


def validate_independent_review(
    db, scope, reviewer_user_id, evidence, *, expected_revision, explanation,
):
    """Return validated variance; this does not approve, close, post or persist.

    The future writer must lock the exact observation and canonical ledger facts
    in one transaction, recheck the revision, and save both immutable actor IDs.
    """
    reviewer_id = reviewer_actor(db, scope, reviewer_user_id)
    if not isinstance(evidence, RecordedCountEvidence):
        raise _unavailable()
    if reviewer_id == evidence.count_actor_id:
        raise HTTPException(403, "The person who counted cannot review their own count.")
    if evidence.drawer_id != scope.drawer_id or type(evidence.business_date) is not date:
        raise _unavailable()
    if any(type(v) is not int or v <= 0 for v in (evidence.shift_session_id, evidence.evidence_revision, expected_revision)):
        raise _unavailable()
    if expected_revision != evidence.evidence_revision:
        raise HTTPException(409, "Count evidence changed; review again.")
    if staff_actor(db, scope, evidence.count_actor_id) != evidence.canonical_staff_id:
        raise HTTPException(403, "Count actor no longer matches canonical Staff evidence.")
    actual, expected = _amount(evidence.actual_php), _amount(evidence.expected_php)
    if actual < 0:
        raise _unavailable()
    variance = actual - expected
    if not isinstance(explanation, str) or len(explanation) > 2000:
        raise HTTPException(422, "Variance explanation invalid.")
    if variance != 0 and not explanation.strip():
        raise HTTPException(422, "Explain the variance before reviewing.")
    return variance
