"""Keep legacy Staff references explicitly unordered."""
from alembic import op
import sqlalchemy as sa

revision = '0030_staff_revision'
down_revision = '0029_cash_denominations'
branch_labels = None
depends_on = None


def upgrade():
    # 0001 creates fresh databases from current model metadata.
    columns = sa.inspect(op.get_bind()).get_columns('external_employee_references')
    if not any(c['name'] == 'source_revision' for c in columns):
        op.add_column('external_employee_references', sa.Column('source_revision', sa.BigInteger(), nullable=True))


def downgrade():
    raise RuntimeError('Removing Staff ordering evidence requires a reviewed restore.')
