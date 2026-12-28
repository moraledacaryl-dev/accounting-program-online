"""Append-only canonical credit binding after Pool receipt credit confirmation."""
from sqlalchemy import ForeignKey,Integer,String,Text,UniqueConstraint,CheckConstraint
from sqlalchemy.orm import Mapped,mapped_column
from app.db.database import Base

class PoolOnlineCanonicalLink(Base):
    __tablename__='pool_online_canonical_links'
    id:Mapped[int]=mapped_column(Integer,primary_key=True)
    observation_id:Mapped[int]=mapped_column(ForeignKey('reception_payment_observations.id'),unique=True,nullable=False)
    first_entry_evidence_id:Mapped[int]=mapped_column(ForeignKey('pool_online_first_entry_evidence.id'),unique=True,nullable=False)
    canonical_transaction_id:Mapped[int]=mapped_column(ForeignKey('money_transactions.id'),unique=True,nullable=False)
    owner_id:Mapped[int]=mapped_column(ForeignKey('users.id'),nullable=False)
    review_revision:Mapped[int]=mapped_column(Integer,nullable=False)
    request_key:Mapped[str]=mapped_column(String(36),nullable=False)
    canonical_hash:Mapped[str]=mapped_column(String(64),nullable=False)
    evidence_json:Mapped[str]=mapped_column(Text,nullable=False)
    evidence_hash:Mapped[str]=mapped_column(String(64),nullable=False)
    linked_at:Mapped[str]=mapped_column(String(40),nullable=False)
    __table_args__=(UniqueConstraint('owner_id','request_key',name='uq_pool_online_link_retry'),CheckConstraint('review_revision>1',name='ck_pool_online_link_revision'))
