import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.reports import management_report
from app.db.database import Base
from app.models import channel_payout_reconciliation  # register payout tables
from app.models.entities import BatchAllocation, StockMovement


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def waste(db):
    db.flush()
    return management_report('2026-04-01', '2026-04-30', db, None)['fnb']['waste_movements']


def movement(**fields):
    values = dict(item_id=1, movement_type='out', reason='Waste',
                  quantity=2, unit_cost=10, total_cost=20, movement_date='2026-04-02')
    return StockMovement(**{**values, **fields})


def test_recorded_waste_is_scoped_and_empty_is_not_a_cost(db):
    db.add_all([movement(movement_date='2026-03-31'), movement(reason='Recipe')])
    assert waste(db) == dict(count=0, costed_count=0, cost_total=None)
    db.add(movement(reason='Spillage'))
    assert waste(db) == dict(count=1, costed_count=1, cost_total=20)


@pytest.mark.parametrize('changes', [dict(unit_cost=0, total_cost=0), dict(movement_type='in'),
                                     dict(total_cost=12), dict(quantity=0)])
def test_one_uncertain_row_holds_total(db, changes):
    db.add_all([movement(), movement(reason='Spoilage', **changes)])
    assert waste(db) == dict(count=2, costed_count=1, cost_total=None)


def test_mixed_fifo_prices_and_missing_batch_cost(db):
    row = movement(total_cost=25)
    db.add(row)
    db.flush()
    parts = [BatchAllocation(stock_movement_id=row.id, batch_id=i, quantity=1,
                             unit_cost=price, total_cost=price) for i, price in enumerate((10, 15), 1)]
    db.add_all(parts)
    assert waste(db) == dict(count=1, costed_count=1, cost_total=25)
    parts[1].unit_cost = parts[1].total_cost = 0
    row.total_cost = 10
    assert waste(db) == dict(count=1, costed_count=0, cost_total=None)
