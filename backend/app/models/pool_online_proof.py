"""Immutable, separately checked original Pool admission receipt."""
from sqlalchemy import ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.database import Base

class PoolOnlineFirstEntryEvidence(Base):
    __tablename__='pool_online_first_entry_evidence'
    id:Mapped[int]=mapped_column(Integer,primary_key=True)
    observation_id:Mapped[int]=mapped_column(ForeignKey('reception_payment_observations.id'),unique=True,nullable=False)
    owner_id:Mapped[int]=mapped_column(ForeignKey('users.id'),nullable=False)
    review_revision:Mapped[int]=mapped_column(Integer,nullable=False)
    canonical_transaction_id:Mapped[int|None]=mapped_column(ForeignKey('money_transactions.id'),unique=True)
    canonical_hash:Mapped[str|None]=mapped_column(String(64))
    evidence_json:Mapped[str]=mapped_column(Text,nullable=False)
    evidence_hash:Mapped[str]=mapped_column(String(64),nullable=False)
    photo_mime:Mapped[str]=mapped_column(String(30),nullable=False)
    photo_sha256:Mapped[str]=mapped_column(String(64),unique=True,nullable=False)
    photo_bytes:Mapped[bytes]=mapped_column(LargeBinary,nullable=False,deferred=True)
    verified_at:Mapped[str]=mapped_column(String(40),nullable=False)
    __table_args__=(CheckConstraint("(canonical_transaction_id IS NULL AND canonical_hash IS NULL) OR (canonical_transaction_id IS NOT NULL AND canonical_hash IS NOT NULL)",name='ck_pool_online_canonical_link'),)
