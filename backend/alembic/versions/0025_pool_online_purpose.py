"""Explicit online Pool purpose, immutable reported window and owner admission proof."""
from alembic import op
import sqlalchemy as sa

revision='0025_pool_online_purpose'
down_revision='0024_pool_cash_certification'
branch_labels=None
depends_on=None
FIELDS=(('payment_purpose',sa.String(16)),('pool_adults',sa.Integer()),('pool_children',sa.Integer()),
        ('pool_service_date',sa.Date()),('pool_window_key',sa.String(64)),('pool_window_start',sa.String(40)),
        ('pool_window_end',sa.String(40)),('pool_mapping_revision',sa.String(80)))
CHECK="(payment_purpose IS NULL OR payment_purpose='other') AND pool_adults IS NULL AND pool_children IS NULL AND pool_service_date IS NULL AND pool_window_key IS NULL AND pool_window_start IS NULL AND pool_window_end IS NULL AND pool_mapping_revision IS NULL OR payment_purpose IS NOT NULL AND payment_purpose='pool' AND pool_adults IS NOT NULL AND pool_children IS NOT NULL AND pool_adults BETWEEN 0 AND 1000 AND pool_children BETWEEN 0 AND 1000 AND pool_adults+pool_children>0 AND pool_service_date IS NOT NULL AND pool_window_key IS NOT NULL AND pool_window_start IS NOT NULL AND pool_window_end IS NOT NULL AND pool_mapping_revision IS NOT NULL"

def upgrade():
    with op.batch_alter_table('reception_payment_observations') as batch:
        for name,kind in FIELDS:batch.add_column(sa.Column(name,kind))
        batch.create_check_constraint('ck_reception_pool_purpose',CHECK)
        batch.create_index('ix_reception_payment_observations_pool_service_date',['pool_service_date'])
    op.create_table('pool_online_first_entry_evidence',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('observation_id',sa.Integer(),sa.ForeignKey('reception_payment_observations.id'),unique=True,nullable=False),
        sa.Column('owner_id',sa.Integer(),sa.ForeignKey('users.id'),nullable=False),
        sa.Column('review_revision',sa.Integer(),nullable=False),
        sa.Column('canonical_transaction_id',sa.Integer(),sa.ForeignKey('money_transactions.id'),unique=True),
        sa.Column('canonical_hash',sa.String(64)),
        sa.Column('evidence_json',sa.Text(),nullable=False),
        sa.Column('evidence_hash',sa.String(64),nullable=False),
        sa.Column('photo_mime',sa.String(30),nullable=False),
        sa.Column('photo_sha256',sa.String(64),unique=True,nullable=False),
        sa.Column('photo_bytes',sa.LargeBinary(),nullable=False),
        sa.Column('verified_at',sa.String(40),nullable=False),
        sa.CheckConstraint("(canonical_transaction_id IS NULL AND canonical_hash IS NULL) OR (canonical_transaction_id IS NOT NULL AND canonical_hash IS NOT NULL)",name='ck_pool_online_canonical_link'))

def downgrade():
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        bind.execute(sa.text('LOCK TABLE reception_payment_observations, pool_online_first_entry_evidence IN ACCESS EXCLUSIVE MODE'))
    if bind.execute(sa.text('SELECT 1 FROM pool_online_first_entry_evidence LIMIT 1')).first() or bind.execute(sa.text('SELECT 1 FROM reception_payment_observations WHERE payment_purpose IS NOT NULL LIMIT 1')).first():
        raise RuntimeError('Pool purpose evidence exists; preserve it and use a corrective forward migration.')
    op.drop_table('pool_online_first_entry_evidence')
    with op.batch_alter_table('reception_payment_observations') as batch:
        batch.drop_index('ix_reception_payment_observations_pool_service_date')
        batch.drop_constraint('ck_reception_pool_purpose',type_='check')
        for field,_ in reversed(FIELDS):batch.drop_column(field)
