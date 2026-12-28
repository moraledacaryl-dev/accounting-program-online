"""Owner-only historical cash source evidence; no posting."""
from alembic import op
import sqlalchemy as sa
revision='0028_historical_cash_evidence'
down_revision='0027_pool_complete_day_evidence'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('historical_cash_evidence',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('source_ref',sa.String(120),nullable=False,unique=True),
        sa.Column('content_hash',sa.String(64),nullable=False),
        sa.Column('source_json',sa.Text(),nullable=False),
        sa.Column('created_by',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('actor_name',sa.String(100),nullable=False),
        sa.Column('created_at',sa.String(40),nullable=False),
        sa.Column('review_decision',sa.String(24)),
        sa.Column('review_reason',sa.Text()),
        sa.Column('reviewed_by',sa.Integer(),sa.ForeignKey('users.id')),
        sa.Column('reviewer_name',sa.String(100)),
        sa.Column('reviewed_at',sa.String(40)),
        sa.CheckConstraint("(review_decision IS NULL AND review_reason IS NULL AND reviewed_by IS NULL AND reviewer_name IS NULL AND reviewed_at IS NULL) OR (review_decision IN ('evidence_checked','held','excluded_duplicate') AND review_reason IS NOT NULL AND reviewed_by IS NOT NULL AND reviewer_name IS NOT NULL AND reviewed_at IS NOT NULL)",name='ck_historical_cash_review'))

def downgrade():
    connection=op.get_bind()
    if connection.dialect.name=='postgresql':
        connection.execute(sa.text('LOCK TABLE historical_cash_evidence IN ACCESS EXCLUSIVE MODE'))
    if connection.execute(sa.text('SELECT 1 FROM historical_cash_evidence LIMIT 1')).first():
        raise RuntimeError('Historical cash evidence exists; preserve it in a corrective forward migration.')
    op.drop_table('historical_cash_evidence')
