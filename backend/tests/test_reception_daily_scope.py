from datetime import date
from decimal import Decimal
from dataclasses import replace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.database import Base
from app.models.entities import ExternalEmployeeReference, FinancialAccount, User
from app.services import reception_daily_scope as policy


@pytest.fixture
def ctx(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        drawer = FinancialAccount(name="Fictional drawer", code="FICTIONAL-DRW",
            account_type="cash_drawer", currency="PHP", is_active=True,
            requires_daily_reconciliation=True, requires_physical_count=True)
        db.add_all([drawer,
            User(id=11, username="fictional-staff", role="front_desk", hashed_password="not-used", is_active=True),
            User(id=12, username="fictional-owner", role="owner", hashed_password="not-used", is_active=True),
            User(id=13, username="fictional-other", role="admin", hashed_password="not-used", is_active=True),
            ExternalEmployeeReference(external_source=policy.STAFF_SOURCE, source_staff_id="101",
                employee_code="FICTIONAL-101", display_name="Fictional Person", department="Reception",
                primary_department="Front Desk", active=True)])
        db.commit()
        monkeypatch.setenv("ACCOUNTING_RECEPTION_DAILY_SCOPE_ENABLED", "true")
        monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID", str(drawer.id))
        monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE", drawer.code)
        monkeypatch.setenv("ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON", '{"11":"101"}')
        monkeypatch.setenv("ACCOUNTING_RECEPTION_DAILY_REVIEWER_IDS_JSON", '["12"]')
        yield db, drawer
    engine.dispose()


def reject(code, callback):
    with pytest.raises(HTTPException) as error:
        callback()
    assert error.value.status_code == code


def test_disabled_and_exact_drawer_scope(ctx, monkeypatch):
    db, drawer = ctx
    monkeypatch.delenv("ACCOUNTING_RECEPTION_DAILY_SCOPE_ENABLED")
    reject(404, lambda: policy.require_scope(db))
    monkeypatch.setenv("ACCOUNTING_RECEPTION_DAILY_SCOPE_ENABLED", "true")
    assert policy.require_scope(db).drawer_id == drawer.id
    drawer.account_type = "bank"
    db.flush()
    reject(503, lambda: policy.require_scope(db))


@pytest.mark.parametrize("variable,value", [
    ("ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON", '{"11":"101","11":"102"}'),
    ("ACCOUNTING_RECEPTION_DAILY_STAFF_USER_LINKS_JSON", '{"11":"101","14":"101"}'),
    ("ACCOUNTING_RECEPTION_DAILY_REVIEWER_IDS_JSON", '["11"]'),
    ("ACCOUNTING_RECEPTION_DAILY_REVIEWER_IDS_JSON", '["12","12"]'),
    ("ACCOUNTING_RECEPTION_DAILY_REVIEWER_IDS_JSON", '[12]'),
    ("ACCOUNTING_RECEPTION_CASH_ACCOUNT_CODE", "OTHER-DRAWER"),
    ("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID", "9"*30),
])
def test_malformed_or_mismatched_scope(ctx, monkeypatch, variable, value):
    db, _ = ctx
    monkeypatch.setenv(variable, value)
    reject(503, lambda: policy.require_scope(db))


def test_only_individual_active_canonical_staff_and_exact_owner(ctx):
    db, _ = ctx
    scope = policy.require_scope(db)
    assert policy.staff_actor(db, scope, 11) == "101"
    assert policy.reviewer_actor(db, scope, 12) == 12
    reject(403, lambda: policy.staff_actor(db, scope, 13))
    reject(403, lambda: policy.reviewer_actor(db, scope, 13))
    reject(403, lambda: policy.reviewer_actor(db, scope, 11))
    user = db.get(User, 11)
    user.must_change_password = True
    db.flush()
    reject(403, lambda: policy.staff_actor(db, scope, 11))
    user.must_change_password = False
    ref = db.query(ExternalEmployeeReference).one()
    ref.primary_department = "Kitchen"
    db.flush()
    reject(403, lambda: policy.staff_actor(db, scope, 11))


def test_review_is_independent_revision_bound_and_never_mutates(ctx):
    db, drawer = ctx
    scope = policy.require_scope(db)
    evidence = policy.RecordedCountEvidence(
        11, "101", drawer.id, 7, date(2026, 12, 27), 3, Decimal("500"), Decimal("495"))
    validate = lambda reviewer=12, record=evidence, revision=3, note="Explain": policy.validate_independent_review(
        db, scope, reviewer, record, expected_revision=revision, explanation=note)
    assert validate() == Decimal("-5")
    reject(403, lambda: validate(reviewer=11))
    reject(403, lambda: validate(record=replace(evidence, canonical_staff_id="999")))
    reject(409, lambda: validate(revision=2))
    reject(503, lambda: validate(record=replace(evidence, drawer_id=drawer.id+1)))
    reject(503, lambda: validate(record=replace(evidence, actual_php=Decimal("NaN"))))
    reject(422, lambda: validate(note=" "))
    assert validate(record=replace(evidence, actual_php=Decimal("500")), note="") == 0
    assert not db.new and not db.dirty and not db.deleted


def test_integration_username_denied_even_if_exact_scope(ctx, monkeypatch):
    db, _ = ctx
    from app.services.auth_service import settings
    scope = policy.require_scope(db)
    monkeypatch.setattr(settings, "integration_username", "fictional-staff")
    reject(403, lambda: policy.staff_actor(db, scope, 11))
    monkeypatch.setattr(settings, "integration_username", "fictional-owner")
    reject(403, lambda: policy.reviewer_actor(db, scope, 12))
