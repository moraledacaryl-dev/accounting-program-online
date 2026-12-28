"""Append-only binding to later posted canonical Pool online credit."""
from alembic import op
import sqlalchemy as sa

revision='0026_pool_online_canonical_link'
down_revision='0025_pool_online_purpose'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('pool_online_canonical_links',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('observation_id',sa.Integer(),sa.ForeignKey('reception_payment_observations.id'),unique=True,nullable=False),
        sa.Column('first_entry_evidence_id',sa.Integer(),sa.ForeignKey('pool_online_first_entry_evidence.id'),unique=True,nullable=False),
        sa.Column('canonical_transaction_id',sa.Integer(),sa.ForeignKey('money_transactions.id'),unique=True,nullable=False),
        sa.Column('owner_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('review_revision',sa.Integer(),nullable=False),
        sa.Column('request_key',sa.String(36),nullable=False),
        sa.Column('canonical_hash',sa.String(64),nullable=False),
        sa.Column('evidence_json',sa.Text(),nullable=False),
        sa.Column('evidence_hash',sa.String(64),nullable=False),
        sa.Column('linked_at',sa.String(40),nullable=False),
        sa.UniqueConstraint('owner_id','request_key',name='uq_pool_online_link_retry'),
        sa.CheckConstraint('review_revision>1',name='ck_pool_online_link_revision'))

def downgrade():
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        bind.execute(sa.text('LOCK TABLE pool_online_canonical_links IN ACCESS EXCLUSIVE MODE'))
    if bind.execute(sa.text('SELECT 1 FROM pool_online_canonical_links LIMIT 1')).first():
        raise RuntimeError('Pool canonical link history exists; preserve evidence and use a corrective forward migration.')
    op.drop_table('pool_online_canonical_links')
