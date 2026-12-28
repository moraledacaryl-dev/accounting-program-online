"""initial schema

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-06-01
"""

from pathlib import Path
import sys
sys.path.append(str(Path(__file__).resolve().parents[2]))

from alembic import op
from app.db.database import Base
import app.models  # noqa: F401

revision = '0001_initial_schema'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    Base.metadata.create_all(bind=op.get_bind(), tables=[table for table in Base.metadata.sorted_tables if table.name not in {"breakfast_allowances", "breakfast_reservations", "breakfast_guest_slots", "breakfast_plan_slots", "reception_payment_observations", "reception_payment_decisions", "cash_custody_observations", "pool_first_entry_evidence", "pool_cash_close_evidence", "pool_online_first_entry_evidence", "pool_online_canonical_links", "pool_complete_day_evidence", "historical_cash_evidence"}])


def downgrade():
    Base.metadata.drop_all(bind=op.get_bind())
