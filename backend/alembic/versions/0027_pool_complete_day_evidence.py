"""Complete owner-reviewed receipt register evidence, no payment posting."""
from alembic import op
import sqlalchemy as sa
revision='0027_pool_complete_day_evidence'
down_revision='0026_pool_online_canonical_link'
branch_labels=None
depends_on=None
def upgrade():
    op.create_table('pool_complete_day_evidence',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('business_date',sa.String(10),nullable=False),
        sa.Column('window_key',sa.String(64),nullable=False),
        sa.Column('owner_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('cash_close_id',sa.Integer(),sa.ForeignKey('pool_cash_close_evidence.id'),nullable=False),
        sa.Column('revision',sa.Integer(),nullable=False),
        sa.Column('previous_id',sa.Integer(),sa.ForeignKey('pool_complete_day_evidence.id'),unique=True),
        sa.Column('request_key',sa.String(36),nullable=False),
        sa.Column('content_hash',sa.String(64),nullable=False),
        sa.Column('evidence_json',sa.Text(),nullable=False),
        sa.Column('register_mime',sa.String(30),nullable=False),
        sa.Column('register_sha256',sa.String(64),unique=True,nullable=False),
        sa.Column('register_bytes',sa.LargeBinary(),nullable=False),
        sa.Column('verified_at',sa.String(40),nullable=False),
        sa.UniqueConstraint('owner_id','request_key',name='uq_pool_complete_retry'),
        sa.UniqueConstraint('business_date','window_key','revision',name='uq_pool_complete_revision'),
        sa.CheckConstraint('(revision=1 AND previous_id IS NULL) OR (revision>1 AND previous_id IS NOT NULL)',name='ck_pool_complete_history'),
        sa.CheckConstraint("register_mime IN ('image/jpeg','image/png','application/pdf')",name='ck_pool_complete_register_mime'))
    op.create_index('ix_pool_complete_day_evidence_business_date','pool_complete_day_evidence',['business_date'])
def downgrade():
    b=op.get_bind()
    if b.dialect.name=='postgresql':b.execute(sa.text('LOCK TABLE pool_complete_day_evidence IN ACCESS EXCLUSIVE MODE'))
    if b.execute(sa.text('SELECT 1 FROM pool_complete_day_evidence LIMIT 1')).first():
        raise RuntimeError('Complete Pool evidence exists; preserve it and use a corrective forward migration.')
    op.drop_table('pool_complete_day_evidence')
