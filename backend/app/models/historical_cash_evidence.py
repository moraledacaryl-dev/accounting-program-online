"""Immutable source observations, not cash ledger entries."""
from sqlalchemy import ForeignKey,Integer,String,Text,CheckConstraint,UniqueConstraint
from sqlalchemy.orm import Mapped,mapped_column
from app.db.database import Base

class HistoricalCashEvidence(Base):
    __tablename__='historical_cash_evidence'
    id:Mapped[int]=mapped_column(Integer,primary_key=True)
    source_ref:Mapped[str]=mapped_column(String(120),nullable=False,unique=True)
    content_hash:Mapped[str]=mapped_column(String(64),nullable=False)
    source_json:Mapped[str]=mapped_column(Text,nullable=False)
    created_by:Mapped[int]=mapped_column(ForeignKey('users.id'),nullable=False)
    actor_name:Mapped[str]=mapped_column(String(100),nullable=False)
    created_at:Mapped[str]=mapped_column(String(40),nullable=False)
    review_decision:Mapped[str|None]=mapped_column(String(24))
    review_reason:Mapped[str|None]=mapped_column(Text)
    reviewed_by:Mapped[int|None]=mapped_column(ForeignKey('users.id'))
    reviewer_name:Mapped[str|None]=mapped_column(String(100))
    reviewed_at:Mapped[str|None]=mapped_column(String(40))
    __table_args__=(CheckConstraint("(review_decision IS NULL AND review_reason IS NULL AND reviewed_by IS NULL AND reviewer_name IS NULL AND reviewed_at IS NULL) OR (review_decision IN ('evidence_checked','held','excluded_duplicate') AND review_reason IS NOT NULL AND reviewed_by IS NOT NULL AND reviewer_name IS NOT NULL AND reviewed_at IS NOT NULL)",name='ck_historical_cash_review'),)
