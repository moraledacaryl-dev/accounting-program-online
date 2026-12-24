"""Explicit dated breakfast allowance and durable POS redemption evidence."""
from alembic import op
import sqlalchemy as sa

revision = '0019_breakfast_entitlement'
down_revision = '0018_staff_password_change'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('breakfast_allowances',
        sa.Column('id', sa.Integer(), primary_key=True), sa.Column('booking_id', sa.Integer(),sa.ForeignKey('bookings.id'),nullable=False),
        sa.Column('service_date',sa.String(10),nullable=False),sa.Column('included_count',sa.Integer(),nullable=False),
        sa.Column('confirmed_by',sa.String(100),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),server_default=sa.func.now()),sa.Column('updated_at',sa.DateTime(timezone=True),server_default=sa.func.now()),
        sa.UniqueConstraint('booking_id','service_date',name='uq_breakfast_allowance_booking_date'))
    op.create_index('ix_breakfast_allowances_booking_id','breakfast_allowances',['booking_id'])
    op.create_table('breakfast_reservations',sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('allowance_id',sa.Integer(),sa.ForeignKey('breakfast_allowances.id'),nullable=False),
        sa.Column('request_digest',sa.String(64),nullable=False),sa.Column('request_json',sa.Text(),nullable=False),
        sa.Column('pos_order_uuid',sa.String(36),unique=True),sa.Column('pos_order_no',sa.String(120)),
        sa.Column('actor_id',sa.Integer(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),server_default=sa.func.now()),sa.Column('updated_at',sa.DateTime(timezone=True),server_default=sa.func.now()))
    op.create_index('ix_breakfast_reservations_allowance_id','breakfast_reservations',['allowance_id'])
    op.create_table('breakfast_guest_slots',sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('allowance_id',sa.Integer(),sa.ForeignKey('breakfast_allowances.id'),nullable=False),
        sa.Column('reservation_id',sa.String(36),sa.ForeignKey('breakfast_reservations.id'),nullable=False),
        sa.Column('guest_slot',sa.Integer(),nullable=False),sa.Column('charge_kind',sa.String(20),nullable=False),
        sa.UniqueConstraint('allowance_id','guest_slot',name='uq_breakfast_guest_slot'))
    op.create_index('ix_breakfast_guest_slots_allowance_id','breakfast_guest_slots',['allowance_id'])
    op.create_index('ix_breakfast_guest_slots_reservation_id','breakfast_guest_slots',['reservation_id'])

def downgrade():
    for name in ('breakfast_guest_slots','breakfast_reservations','breakfast_allowances'):
        if op.get_bind().execute(sa.text(f'SELECT COUNT(*) FROM {name}')).scalar_one():
            raise RuntimeError('Breakfast entitlement evidence exists; use a corrective forward migration.')
    op.drop_table('breakfast_guest_slots')
    op.drop_table('breakfast_reservations')
    op.drop_table('breakfast_allowances')
