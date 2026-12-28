"""Independent complete-register attestation, no financial transaction mutation."""
from sqlalchemy import CheckConstraint,ForeignKey,Integer,LargeBinary,String,Text,UniqueConstraint
from sqlalchemy.orm import Mapped,mapped_column
from app.db.database import Base

class PoolCompleteDayEvidence(Base):
    __tablename__='pool_complete_day_evidence'
    id:Mapped[int]=mapped_column(Integer,primary_key=True)
    business_date:Mapped[str]=mapped_column(String(10),nullable=False,index=True)
    window_key:Mapped[str]=mapped_column(String(64),nullable=False)
    owner_id:Mapped[int]=mapped_column(ForeignKey('users.id'),nullable=False)
    cash_close_id:Mapped[int]=mapped_column(ForeignKey('pool_cash_close_evidence.id'),nullable=False)
    revision:Mapped[int]=mapped_column(Integer,nullable=False)
    previous_id:Mapped[int|None]=mapped_column(ForeignKey('pool_complete_day_evidence.id'),unique=True)
    request_key:Mapped[str]=mapped_column(String(36),nullable=False)
    content_hash:Mapped[str]=mapped_column(String(64),nullable=False)
    evidence_json:Mapped[str]=mapped_column(Text,nullable=False)
    register_mime:Mapped[str]=mapped_column(String(30),nullable=False)
    register_sha256:Mapped[str]=mapped_column(String(64),unique=True,nullable=False)
    register_bytes:Mapped[bytes]=mapped_column(LargeBinary,nullable=False,deferred=True)
    verified_at:Mapped[str]=mapped_column(String(40),nullable=False)
    __table_args__=(UniqueConstraint('owner_id','request_key',name='uq_pool_complete_retry'),
        UniqueConstraint('business_date','window_key','revision',name='uq_pool_complete_revision'),
        CheckConstraint('(revision=1 AND previous_id IS NULL) OR (revision>1 AND previous_id IS NOT NULL)',name='ck_pool_complete_history'),
        CheckConstraint("register_mime IN ('image/jpeg','image/png','application/pdf')",name='ck_pool_complete_register_mime'))
