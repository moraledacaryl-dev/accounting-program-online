"""Create isolated, default-off Reception payment observations."""
from alembic import op
import sqlalchemy as sa

revision = '0021_reception_payment_evidence'
down_revision = '0020_breakfast_preselection'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('reception_payment_observations',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('actor_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('canonical_staff_id', sa.String(20), nullable=False),
        sa.Column('actor_display_name',sa.String(255),nullable=False),
        sa.Column('request_key', sa.String(36), nullable=False),
        sa.Column('payload_hash', sa.String(64), nullable=False),
        sa.Column('business_date', sa.Date(), nullable=False),
        sa.Column('method', sa.String(30), nullable=False),
        sa.Column('amount', sa.Numeric(16, 2), nullable=False),
        sa.Column('issuer_receipt_no', sa.String(120)),
        sa.Column('online_reference', sa.String(120)),
        sa.Column('normalized_online_reference',sa.String(120)),
        sa.Column('normalized_receipt_no',sa.String(120)),
        sa.Column('online_key', sa.String(64), unique=True),
        sa.Column('receipt_key', sa.String(64), unique=True),
        sa.Column('missing_reference_reason', sa.Text()),
        sa.Column('booking_reference', sa.String(120)),
        sa.Column('folio_reference', sa.String(120)),
        sa.Column('note', sa.Text()),
        sa.Column('photo_mime', sa.String(30)),
        sa.Column('photo_sha256', sa.String(64)),
        sa.Column('photo_bytes', sa.LargeBinary()),
        sa.Column('status', sa.String(40), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('has_candidate_duplicate', sa.Boolean(), nullable=False),
        sa.Column('reviewer_id', sa.Integer(), sa.ForeignKey('users.id')),
        sa.Column('reviewed_at', sa.DateTime(timezone=True)),
        sa.Column('review_reason', sa.Text()),
        sa.Column('verified_credit_date', sa.Date()),
        sa.Column('verified_credit_reference', sa.String(120)),
        sa.Column('normalized_credit_reference',sa.String(120)),
        sa.Column('verified_receiving_account_id',sa.Integer(),sa.ForeignKey('financial_accounts.id')),
        sa.Column('verified_receiving_account_code',sa.String(80)),
        sa.Column('verified_credit_key', sa.String(64), unique=True),
        sa.Column('existing_transaction_id', sa.Integer(), sa.ForeignKey('money_transactions.id'), unique=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('actor_id','request_key',name='uq_reception_payment_request'),
        sa.CheckConstraint("amount > 0",name='ck_reception_payment_positive'),
        sa.CheckConstraint("method IN ('bank_transfer','gcash')",name='ck_reception_payment_online_only'),
        sa.CheckConstraint("status IN ('unconfirmed','discrepancy','received_pending_posting','linked_existing')",name='ck_reception_payment_status'),
        sa.CheckConstraint("status NOT IN ('received_pending_posting','linked_existing') OR (verified_receiving_account_id IS NOT NULL AND verified_receiving_account_code IS NOT NULL AND verified_credit_key IS NOT NULL)",name='ck_reception_verified_destination'))
    for key in ('actor_id','business_date','photo_sha256','status','normalized_online_reference','normalized_receipt_no','normalized_credit_reference'):
        op.create_index('ix_reception_payment_observations_'+key,'reception_payment_observations',[key],unique=(key=='photo_sha256'))

    op.create_table('reception_payment_decisions',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('observation_id',sa.Integer(),sa.ForeignKey('reception_payment_observations.id'),nullable=False),
        sa.Column('revision',sa.Integer(),nullable=False),
        sa.Column('reviewer_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('action',sa.String(40),nullable=False),
        sa.Column('reason',sa.Text(),nullable=False),
        sa.Column('credit_date',sa.Date()),
        sa.Column('credit_reference',sa.String(120)),
        sa.Column('receiving_account_id',sa.Integer(),sa.ForeignKey('financial_accounts.id')),
        sa.Column('receiving_account_code',sa.String(80)),
        sa.Column('credit_amount',sa.Numeric(16,2)),
        sa.Column('existing_transaction_id',sa.Integer(),sa.ForeignKey('money_transactions.id')),
        sa.Column('created_at',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.UniqueConstraint('observation_id','revision',name='uq_reception_payment_decision_revision'))
    op.create_index('ix_reception_payment_decisions_observation_id','reception_payment_decisions',['observation_id'])


def downgrade():
    if op.get_bind().execute(sa.text('SELECT COUNT(*) FROM reception_payment_observations')).scalar_one():
        raise RuntimeError('Payment evidence exists; retain it and use a corrective forward migration.')
    op.drop_table('reception_payment_decisions')
    op.drop_table('reception_payment_observations')
