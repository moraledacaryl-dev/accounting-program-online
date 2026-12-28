"""Named per-box physical cash custody evidence, not a ledger."""
from alembic import op
import sqlalchemy as sa
revision='0023_cash_custody_observations'
down_revision='0022_payment_destination_labels'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('cash_custody_observations',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('account_id',sa.Integer(),sa.ForeignKey('financial_accounts.id'),nullable=False),
        sa.Column('account_key',sa.String(40),nullable=False),
        sa.Column('account_code',sa.String(80),nullable=False),
        sa.Column('active_account_id',sa.Integer(),sa.ForeignKey('financial_accounts.id'),unique=True),
        sa.Column('actor_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('actor_username',sa.String(100),nullable=False),
        sa.Column('staff_id',sa.String(120),nullable=False),
        sa.Column('request_key',sa.String(36),nullable=False),
        sa.Column('business_date',sa.String(10),nullable=False),
        sa.Column('opening_amount',sa.Numeric(16,2),nullable=False),
        sa.Column('opened_at',sa.String(40),nullable=False),
        sa.Column('opening_note',sa.Text(),nullable=False),
        sa.Column('closing_amount',sa.Numeric(16,2)),
        sa.Column('closed_at',sa.String(40)),
        sa.Column('closing_business_date',sa.String(10)),
        sa.Column('closing_note',sa.Text()),
        sa.Column('reviewer_id',sa.Integer(),sa.ForeignKey('users.id')),
        sa.Column('reviewer_username',sa.String(100)),
        sa.Column('reviewed_at',sa.String(40)),
        sa.Column('review_decision',sa.String(20)),
        sa.Column('review_reason',sa.Text()),
        sa.UniqueConstraint('actor_id','request_key',name='uq_cash_custody_retry'),
        sa.CheckConstraint('opening_amount >= 0 AND (closing_amount IS NULL OR closing_amount >= 0)',name='ck_cash_custody_nonnegative'),
        sa.CheckConstraint('(active_account_id IS NOT NULL AND active_account_id = account_id AND closing_amount IS NULL AND closed_at IS NULL AND closing_business_date IS NULL AND closing_note IS NULL) OR (active_account_id IS NULL AND closing_amount IS NOT NULL AND closed_at IS NOT NULL AND closing_business_date IS NOT NULL AND closing_note IS NOT NULL)',name='ck_cash_custody_closed'),
        sa.CheckConstraint("review_decision IS NULL OR (active_account_id IS NULL AND reviewer_id IS NOT NULL AND reviewer_id <> actor_id AND reviewed_at IS NOT NULL AND review_decision IN ('verified','held'))",name='ck_cash_custody_review'))
    for field in ('account_id','actor_id','business_date'):
        op.create_index('ix_cash_custody_observations_'+field,'cash_custody_observations',[field])

def downgrade():
    if op.get_bind().execute(sa.text('SELECT COUNT(*) FROM cash_custody_observations')).scalar_one():
        raise RuntimeError('Cash custody evidence exists; retain it and use a corrective forward migration.')
    op.drop_table('cash_custody_observations')
