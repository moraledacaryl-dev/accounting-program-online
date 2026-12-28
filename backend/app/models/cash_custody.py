"""Physical cash observations only: never money transactions or adjustments."""
from decimal import Decimal
from sqlalchemy import CheckConstraint, ForeignKey, Integer, JSON, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.database import Base

class CashCustodyObservation(Base):
    __tablename__='cash_custody_observations'
    id: Mapped[int]=mapped_column(Integer,primary_key=True)
    account_id: Mapped[int]=mapped_column(ForeignKey('financial_accounts.id'),nullable=False,index=True)
    account_key: Mapped[str]=mapped_column(String(40),nullable=False)
    account_code: Mapped[str]=mapped_column(String(80),nullable=False)
    active_account_id: Mapped[int | None]=mapped_column(ForeignKey('financial_accounts.id'),unique=True)
    actor_id: Mapped[int]=mapped_column(ForeignKey('users.id'),nullable=False,index=True)
    actor_username: Mapped[str]=mapped_column(String(100),nullable=False)
    staff_id: Mapped[str]=mapped_column(String(120),nullable=False)
    request_key: Mapped[str]=mapped_column(String(36),nullable=False)
    business_date: Mapped[str]=mapped_column(String(10),nullable=False,index=True)
    opening_amount: Mapped[Decimal]=mapped_column(Numeric(16,2),nullable=False)
    opening_denominations: Mapped[dict | None]=mapped_column(JSON(none_as_null=True),nullable=True)
    opened_at: Mapped[str]=mapped_column(String(40),nullable=False)
    opening_note: Mapped[str]=mapped_column(Text,nullable=False)
    closing_amount: Mapped[Decimal | None]=mapped_column(Numeric(16,2))
    closing_denominations: Mapped[dict | None]=mapped_column(JSON(none_as_null=True),nullable=True)
    closed_at: Mapped[str | None]=mapped_column(String(40))
    closing_business_date: Mapped[str | None]=mapped_column(String(10))
    closing_note: Mapped[str | None]=mapped_column(Text)
    reviewer_id: Mapped[int | None]=mapped_column(ForeignKey('users.id'))
    reviewer_username: Mapped[str | None]=mapped_column(String(100))
    reviewed_at: Mapped[str | None]=mapped_column(String(40))
    review_decision: Mapped[str | None]=mapped_column(String(20))
    review_reason: Mapped[str | None]=mapped_column(Text)
    __table_args__=(
        UniqueConstraint('actor_id','request_key',name='uq_cash_custody_retry'),
        CheckConstraint('opening_amount >= 0 AND (closing_amount IS NULL OR closing_amount >= 0)',name='ck_cash_custody_nonnegative'),
        CheckConstraint('(active_account_id IS NOT NULL AND active_account_id = account_id AND closing_amount IS NULL AND closed_at IS NULL AND closing_business_date IS NULL AND closing_note IS NULL) OR (active_account_id IS NULL AND closing_amount IS NOT NULL AND closed_at IS NOT NULL AND closing_business_date IS NOT NULL AND closing_note IS NOT NULL)',name='ck_cash_custody_closed'),
        CheckConstraint("review_decision IS NULL OR (active_account_id IS NULL AND reviewer_id IS NOT NULL AND reviewer_id <> actor_id AND reviewed_at IS NOT NULL AND review_decision IN ('verified','held'))",name='ck_cash_custody_review'),
    )
