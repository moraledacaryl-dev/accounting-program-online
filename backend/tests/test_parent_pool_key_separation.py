"""Source-only collision regression: no credentials may be borrowed by the parent lane."""
import pytest
from fastapi import HTTPException
from app.api import reception_booking_source as booking, reception_booking_schedule as schedule
from app.api import reception_cash as cash, breakfast_entitlement as breakfast, pool_complete_day as pool

KEY = "Fict-Parent-Source-Kd69BZ5rVLq7HwAT38"
PARENT = "ACCOUNTING_PARENT_POOL_PAYMENTS_KEY"

@pytest.mark.parametrize("key_name,guard,config", [
    ("ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_KEY", booking._configured_scope,
     {"ACCOUNTING_RECEPTION_BOOKINGS_EVIDENCE_ENABLED":"true","ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID":"253718"}),
    ("ACCOUNTING_PARENT_ROOM_REGISTRY_KEY", booking._parent_registry_scope,
     {"ACCOUNTING_PARENT_ROOM_REGISTRY_ENABLED":"true","ACCOUNTING_RECEPTION_BOOKING_MIRROR_LIST_ENABLED":"true",
      "ACCOUNTING_PARENT_ROOM_REGISTRY_PROPERTY_ID":"253718","ACCOUNTING_RECEPTION_BOOKINGS_PROPERTY_ID":"253718"}),
    ("ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_KEY", schedule._configured_scope,
     {"ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_ENABLED":"true","ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_ID":"253718",
      "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE":"Asia/Manila",
      "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_PROPERTY_TIMEZONE_VERIFIED":"true",
      "ACCOUNTING_RECEPTION_BOOKING_SCHEDULE_BEDS24_TOKEN":"Fict-Provider-Token-d2k938jH73x"}),
    ("ACCOUNTING_POS_BREAKFAST_KEY", breakfast.configured_key, {}),
])
def test_legacy_guard_rejects_parent_key(monkeypatch,key_name,guard,config):
    for name,value in config.items(): monkeypatch.setenv(name,value)
    monkeypatch.setenv(key_name,KEY)
    monkeypatch.delenv(PARENT,raising=False)
    assert guard() is not None
    monkeypatch.setenv(PARENT," "+KEY+" ")
    assert guard() is None

def test_cash_and_receipt_guards_reject_parent_key(monkeypatch):
    monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ENABLED","true")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID","1")
    monkeypatch.setenv("ACCOUNTING_RECEPTION_CASH_KEY",KEY)
    monkeypatch.delenv(PARENT,raising=False)
    assert cash.configured_scope()[0] == KEY
    monkeypatch.setenv(PARENT,KEY)
    with pytest.raises(HTTPException) as e: cash.configured_scope()
    assert e.value.status_code==503
    monkeypatch.delenv("ACCOUNTING_RECEPTION_CASH_KEY")
    monkeypatch.setenv("ACCOUNTING_POOL_RECEIPTS_KEY",KEY)
    with pytest.raises(ValueError): pool._authorized_key()
    with pytest.raises(ValueError): pool._authorized_key(PARENT)
