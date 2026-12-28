"""Store owner-attested pool receipt and cash-only close evidence."""
from alembic import op
import sqlalchemy as sa

revision='0024_pool_cash_certification'
down_revision='0023_cash_custody_observations'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('pool_first_entry_evidence',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('transaction_id',sa.Integer(),sa.ForeignKey('money_transactions.id'),unique=True,nullable=False),
        sa.Column('owner_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('account_id',sa.Integer(),sa.ForeignKey('financial_accounts.id'),nullable=False),
        sa.Column('business_date',sa.String(10),nullable=False),
        sa.Column('window_key',sa.String(64),nullable=False),
        sa.Column('request_key',sa.String(36),nullable=False),
        sa.Column('content_hash',sa.String(64),nullable=False),
        sa.Column('source_hash',sa.String(64),nullable=False),
        sa.Column('evidence_json',sa.Text(),nullable=False),
        sa.Column('photo_mime',sa.String(30),nullable=False),
        sa.Column('photo_sha256',sa.String(64),unique=True,nullable=False),
        sa.Column('photo_bytes',sa.LargeBinary(),nullable=False),
        sa.Column('verified_at',sa.String(40),nullable=False),
        sa.UniqueConstraint('owner_id','request_key',name='uq_pool_first_entry_retry'),
        sa.CheckConstraint("photo_mime IN ('image/jpeg','image/png')",name='ck_pool_first_entry_image'))
    op.create_index('ix_pool_first_entry_evidence_business_date','pool_first_entry_evidence',['business_date'])
    op.create_table('pool_cash_close_evidence',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('account_id',sa.Integer(),sa.ForeignKey('financial_accounts.id'),nullable=False),
        sa.Column('custody_id',sa.Integer(),sa.ForeignKey('cash_custody_observations.id'),nullable=False),
        sa.Column('owner_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('business_date',sa.String(10),nullable=False),
        sa.Column('window_key',sa.String(64),nullable=False),
        sa.Column('revision',sa.Integer(),nullable=False),
        sa.Column('previous_id',sa.Integer(),sa.ForeignKey('pool_cash_close_evidence.id'),unique=True),
        sa.Column('request_key',sa.String(36),nullable=False),
        sa.Column('content_hash',sa.String(64),nullable=False),
        sa.Column('evidence_json',sa.Text(),nullable=False),
        sa.Column('verified_at',sa.String(40),nullable=False),
        sa.UniqueConstraint('owner_id','request_key',name='uq_pool_cash_close_retry'),
        sa.UniqueConstraint('account_id','business_date','window_key','revision',name='uq_pool_cash_close_revision'),
        sa.CheckConstraint('(revision = 1 AND previous_id IS NULL) OR (revision > 1 AND previous_id IS NOT NULL)',name='ck_pool_cash_close_history'))
    op.create_index('ix_pool_cash_close_evidence_business_date','pool_cash_close_evidence',['business_date'])


def downgrade():
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        bind.execute(sa.text('LOCK TABLE pool_first_entry_evidence, pool_cash_close_evidence IN ACCESS EXCLUSIVE MODE'))
    for table in ('pool_first_entry_evidence','pool_cash_close_evidence'):
        if bind.execute(sa.text(f'SELECT 1 FROM {table} LIMIT 1')).first():
            raise RuntimeError('Pool evidence exists; preserve it and use a corrective forward migration.')
    op.drop_table('pool_cash_close_evidence')
    op.drop_table('pool_first_entry_evidence')
