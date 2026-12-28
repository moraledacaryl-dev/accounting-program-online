"""Optional denomination observations, preserving all existing custody rows."""
from alembic import op
import sqlalchemy as sa

revision = '0028_cash_denominations'
down_revision = '0027_pool_complete_day_evidence'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('cash_custody_observations', sa.Column('opening_denominations', sa.JSON(none_as_null=True), nullable=True))
    op.add_column('cash_custody_observations', sa.Column('closing_denominations', sa.JSON(none_as_null=True), nullable=True))


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        bind.execute(sa.text('LOCK TABLE cash_custody_observations IN ACCESS EXCLUSIVE MODE'))
    populated = bind.execute(sa.text(
        'SELECT COUNT(*) FROM cash_custody_observations '
        'WHERE opening_denominations IS NOT NULL OR closing_denominations IS NOT NULL'
    )).scalar()
    if populated:
        raise RuntimeError('Cannot downgrade while denomination evidence exists.')
    op.drop_column('cash_custody_observations', 'closing_denominations')
    op.drop_column('cash_custody_observations', 'opening_denominations')
