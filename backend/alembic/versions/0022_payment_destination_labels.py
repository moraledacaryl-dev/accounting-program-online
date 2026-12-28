"""Snapshot staff-reported friendly destination independently of owner proof."""
from alembic import op
import sqlalchemy as sa

revision='0022_payment_destination_labels'
down_revision='0021_reception_payment_evidence'
branch_labels=None
depends_on=None


def upgrade():
    op.add_column('reception_payment_observations',sa.Column('reported_destination_key',sa.String(40)))
    op.add_column('reception_payment_observations',sa.Column('reported_destination_label',sa.String(80)))
    op.add_column('reception_payment_observations',sa.Column('reported_destination_account_id',sa.Integer()))
    op.add_column('reception_payment_observations',sa.Column('reported_destination_account_code',sa.String(80)))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT COUNT(*) FROM reception_payment_observations WHERE reported_destination_key IS NOT NULL")).scalar_one():
        raise RuntimeError('Destination evidence exists; retain it and use a corrective forward migration.')
    with op.batch_alter_table('reception_payment_observations') as batch:
        for name in ('reported_destination_account_code','reported_destination_account_id','reported_destination_label','reported_destination_key'):
            batch.drop_column(name)
