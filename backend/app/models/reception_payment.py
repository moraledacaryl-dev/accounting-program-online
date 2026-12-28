"""Isolated staff payment evidence. Not a receipt issuance or financial ledger."""
from datetime import date, datetime
from decimal import Decimal
from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, LargeBinary, Numeric, String, Text, UniqueConstraint, CheckConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class ReceptionPaymentObservation(Base):
    __tablename__ = 'reception_payment_observations'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey('users.id'), nullable=False, index=True)
    canonical_staff_id: Mapped[str] = mapped_column(String(20), nullable=False)
    actor_display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    request_key: Mapped[str] = mapped_column(String(36), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    business_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    method: Mapped[str] = mapped_column(String(30), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(16, 2), nullable=False)
    issuer_receipt_no: Mapped[str | None] = mapped_column(String(120))
    reported_destination_key: Mapped[str | None] = mapped_column(String(40))
    reported_destination_label: Mapped[str | None] = mapped_column(String(80))
    reported_destination_account_id: Mapped[int | None] = mapped_column(Integer)
    reported_destination_account_code: Mapped[str | None] = mapped_column(String(80))
    online_reference: Mapped[str | None] = mapped_column(String(120))
    normalized_online_reference: Mapped[str | None] = mapped_column(String(120), index=True)
    normalized_receipt_no: Mapped[str | None] = mapped_column(String(120), index=True)
    online_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    receipt_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    missing_reference_reason: Mapped[str | None] = mapped_column(Text)
    booking_reference: Mapped[str | None] = mapped_column(String(120))
    folio_reference: Mapped[str | None] = mapped_column(String(120))
    note: Mapped[str | None] = mapped_column(Text)
    payment_purpose: Mapped[str | None] = mapped_column(String(16))
    pool_adults: Mapped[int | None] = mapped_column(Integer)
    pool_children: Mapped[int | None] = mapped_column(Integer)
    pool_service_date: Mapped[date | None] = mapped_column(Date, index=True)
    pool_window_key: Mapped[str | None] = mapped_column(String(64))
    pool_window_start: Mapped[str | None] = mapped_column(String(40))
    pool_window_end: Mapped[str | None] = mapped_column(String(40))
    pool_mapping_revision: Mapped[str | None] = mapped_column(String(80))
    photo_mime: Mapped[str | None] = mapped_column(String(30))
    photo_sha256: Mapped[str | None] = mapped_column(String(64), index=True, unique=True)
    photo_bytes: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    has_candidate_duplicate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey('users.id'))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_reason: Mapped[str | None] = mapped_column(Text)
    verified_credit_date: Mapped[date | None] = mapped_column(Date)
    verified_credit_reference: Mapped[str | None] = mapped_column(String(120))
    normalized_credit_reference: Mapped[str | None] = mapped_column(String(120), index=True)
    verified_receiving_account_id: Mapped[int | None] = mapped_column(ForeignKey('financial_accounts.id'))
    verified_receiving_account_code: Mapped[str | None] = mapped_column(String(80))
    verified_credit_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    # Link only to an existing authoritative record; never create a payment here.
    existing_transaction_id: Mapped[int | None] = mapped_column(ForeignKey('money_transactions.id'), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (
        UniqueConstraint('actor_id', 'request_key', name='uq_reception_payment_request'),
        CheckConstraint("amount > 0", name='ck_reception_payment_positive'),
        CheckConstraint("(payment_purpose IS NULL OR payment_purpose='other') AND pool_adults IS NULL AND pool_children IS NULL AND pool_service_date IS NULL AND pool_window_key IS NULL AND pool_window_start IS NULL AND pool_window_end IS NULL AND pool_mapping_revision IS NULL OR payment_purpose IS NOT NULL AND payment_purpose='pool' AND pool_adults IS NOT NULL AND pool_children IS NOT NULL AND pool_adults BETWEEN 0 AND 1000 AND pool_children BETWEEN 0 AND 1000 AND pool_adults+pool_children>0 AND pool_service_date IS NOT NULL AND pool_window_key IS NOT NULL AND pool_window_start IS NOT NULL AND pool_window_end IS NOT NULL AND pool_mapping_revision IS NOT NULL",name='ck_reception_pool_purpose'),
        CheckConstraint("method IN ('bank_transfer','gcash')", name='ck_reception_payment_online_only'),
        CheckConstraint("status IN ('unconfirmed','discrepancy','received_pending_posting','linked_existing')", name='ck_reception_payment_status'),
        CheckConstraint("status NOT IN ('received_pending_posting','linked_existing') OR (verified_receiving_account_id IS NOT NULL AND verified_receiving_account_code IS NOT NULL AND verified_credit_key IS NOT NULL)",name='ck_reception_verified_destination'),
    )

class ReceptionPaymentDecision(Base):
    """Append-only decision history; latest state on the observation is a projection."""
    __tablename__ = 'reception_payment_decisions'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    observation_id: Mapped[int] = mapped_column(ForeignKey('reception_payment_observations.id'), nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    reviewer_id: Mapped[int] = mapped_column(ForeignKey('users.id'), nullable=False)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    credit_date: Mapped[date | None] = mapped_column(Date)
    credit_reference: Mapped[str | None] = mapped_column(String(120))
    receiving_account_id: Mapped[int | None] = mapped_column(ForeignKey('financial_accounts.id'))
    receiving_account_code: Mapped[str | None] = mapped_column(String(80))
    credit_amount: Mapped[Decimal | None] = mapped_column(Numeric(16, 2))
    existing_transaction_id: Mapped[int | None] = mapped_column(ForeignKey('money_transactions.id'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (UniqueConstraint('observation_id','revision',name='uq_reception_payment_decision_revision'),)
