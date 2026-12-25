"""Add non-financial dated breakfast planning slots."""
from alembic import op
import sqlalchemy as sa

revision = '0020_breakfast_preselection'
down_revision = '0019_breakfast_entitlement'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('breakfast_plan_slots', sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('allowance_id',sa.Integer(),sa.ForeignKey('breakfast_allowances.id'),nullable=False),
        sa.Column('guest_slot',sa.Integer(),nullable=False),
        sa.Column('catalog_item_id',sa.Integer(),nullable=False),
        sa.Column('meal_name',sa.String(255),nullable=False),
        sa.Column('drink_choice',sa.String(30),nullable=False),
        sa.Column('note',sa.Text(),nullable=False),
        sa.Column('revision',sa.Integer(),nullable=False),
        sa.Column('status',sa.String(20),nullable=False),
        sa.Column('updated_by',sa.String(100),nullable=False),
        sa.Column('reservation_id',sa.String(36),sa.ForeignKey('breakfast_reservations.id')),
        sa.Column('created_at',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.Column('updated_at',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.UniqueConstraint('allowance_id','guest_slot',name='uq_breakfast_plan_slot'))
    op.create_index('ix_breakfast_plan_slots_allowance_id','breakfast_plan_slots',['allowance_id'])

def downgrade():
    if op.get_bind().execute(sa.text('SELECT COUNT(*) FROM breakfast_plan_slots')).scalar_one():
        raise RuntimeError('Breakfast plan evidence exists; use a corrective forward migration.')
    op.drop_table('breakfast_plan_slots')
