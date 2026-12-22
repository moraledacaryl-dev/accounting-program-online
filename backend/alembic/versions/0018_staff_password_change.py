"""Require human accounts given temporary credentials to choose a password."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = '0018_staff_password_change'
down_revision = '0017_journal_linkage_review'
branch_labels = None
depends_on = None

def upgrade():
    columns = {column['name'] for column in inspect(op.get_bind()).get_columns('users')}
    if 'must_change_password' not in columns:
        op.add_column('users', sa.Column('must_change_password', sa.Boolean(), nullable=False, server_default=sa.false()))
    if 'session_version' not in columns:
        op.add_column('users', sa.Column('session_version', sa.Integer(), nullable=False, server_default='0'))

def downgrade():
    op.drop_column('users', 'session_version')
    op.drop_column('users', 'must_change_password')
