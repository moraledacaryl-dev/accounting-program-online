"""Durable owner-reviewed Pool Money evidence; not a ledger."""
from sqlalchemy import CheckConstraint, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.database import Base


class PoolFirstEntryEvidence(Base):
    __tablename__ = 'pool_first_entry_evidence'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey('money_transactions.id'), unique=True, nullable=False)
    owner_id: Mapped[int] = mapped_column(ForeignKey('users.id'), nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey('financial_accounts.id'), nullable=False)
    business_date: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    window_key: Mapped[str] = mapped_column(String(64), nullable=False)
    request_key: Mapped[str] = mapped_column(String(36), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    photo_mime: Mapped[str] = mapped_column(String(30), nullable=False)
    photo_sha256: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    photo_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    verified_at: Mapped[str] = mapped_column(String(40), nullable=False)
    __table_args__ = (
        UniqueConstraint('owner_id','request_key',name='uq_pool_first_entry_retry'),
        CheckConstraint("photo_mime IN ('image/jpeg','image/png')",name='ck_pool_first_entry_image'),
    )


class PoolCashCloseEvidence(Base):
    __tablename__ = 'pool_cash_close_evidence'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey('financial_accounts.id'), nullable=False)
    custody_id: Mapped[int] = mapped_column(ForeignKey('cash_custody_observations.id'), nullable=False)
    owner_id: Mapped[int] = mapped_column(ForeignKey('users.id'), nullable=False)
    business_date: Mapped[str] = mapped_column(String(10), nullable=False,index=True)
    window_key: Mapped[str] = mapped_column(String(64), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_id: Mapped[int | None] = mapped_column(ForeignKey('pool_cash_close_evidence.id'), unique=True)
    request_key: Mapped[str] = mapped_column(String(36), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    verified_at: Mapped[str] = mapped_column(String(40), nullable=False)
    __table_args__=(
        UniqueConstraint('owner_id','request_key',name='uq_pool_cash_close_retry'),
        UniqueConstraint('account_id','business_date','window_key','revision',name='uq_pool_cash_close_revision'),
        CheckConstraint('(revision = 1 AND previous_id IS NULL) OR (revision > 1 AND previous_id IS NOT NULL)',name='ck_pool_cash_close_history'),
    )
