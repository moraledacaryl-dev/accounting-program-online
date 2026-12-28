"""Accounting → Operations #301. Pure projection, never a payment command."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import re
from zoneinfo import ZoneInfo

MANILA = ZoneInfo("Asia/Manila")


@dataclass(frozen=True)
class Approval:
    """Required immutable owner attestation, bound to one first-entry receipt."""
    transaction_id: int
    reference_digest: str
    recorder_id: int
    staff_id: str
    owner_id: int
    window_key: str
    adults: int
    children: int
    cash_centavos: int


@dataclass(frozen=True)
class ClosedDay:
    """Trusted server evidence only. Never construct from an HTTP payload."""
    business_date: date
    windows: tuple[tuple[str, datetime, datetime], ...]
    mapping_revision: str
    account_id: int
    account_code: str
    taxonomy_id: int
    fetched_at: datetime
    complete_cash_only_first_entries: bool
    approvals: tuple[Approval, ...]
    unresolved_adjustments: bool = True


def require(condition):
    if not condition:
        raise ValueError("Pool evidence unavailable")


def snapshot(day, proof, rows, now):
    """rows are fully scoped (canonical transaction, structured #463 marker) pairs."""
    require(type(day) is date and isinstance(proof, ClosedDay) and proof.business_date == day)
    require(proof.unresolved_adjustments is False)
    require(all(type(i) is int and i > 0 for i in (proof.account_id, proof.taxonomy_id)))
    require(proof.complete_cash_only_first_entries is True and len(proof.windows) == 1)
    key, start, end = proof.windows[0]
    require(re.fullmatch(day.isoformat() + r":[a-z][a-z0-9-]{0,24}", key))
    require(re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", proof.mapping_revision))
    for instant in (start, end, proof.fetched_at, now):
        require(isinstance(instant, datetime) and instant.utcoffset() is not None)
    require(not any(t.second or t.microsecond for t in (start, end)))
    require(start.astimezone(MANILA).date() == end.astimezone(MANILA).date() == day)
    require(start < end <= proof.fetched_at <= now and now - proof.fetched_at <= timedelta(minutes=10))
    require(len(proof.approvals) <= 1000)
    expected = {}
    for a in proof.approvals:
        require(isinstance(a, Approval) and a.window_key == key and a.transaction_id not in expected)
        require(all(type(i) is int and i > 0 for i in
                    (a.transaction_id, a.recorder_id, a.owner_id, a.cash_centavos)))
        require(a.owner_id != a.recorder_id and re.fullmatch(r"[1-9][0-9]{0,18}", a.staff_id))
        require(int(a.staff_id) <= 2**63 - 1)
        require(all(type(q) is int and 0 <= q <= 1000 for q in (a.adults, a.children)))
        require(a.adults + a.children > 0)
        expected[a.transaction_id] = a

    receipts, seen = [], set()
    total = quantity = 0
    for row, marker in rows:
        require(row.external_source == "daily_cash_staff" and row.financial_account_id == proof.account_id)
        require(row.transaction_date == day.isoformat() and row.direction == "in" and row.payment_method == "cash")
        require(row.is_reversed is False and row.reversed_from_id is None)
        require(marker["account"] == "pool_money" and marker["category"] == "pool_sales")
        ref = row.reference_no
        require(ref == ref.strip() and re.fullmatch(r"[A-Z0-9][A-Z0-9 ._/-]{0,119}", ref))
        digest = sha256(ref.encode()).hexdigest()
        require(row.external_id == digest and digest not in seen)
        seen.add(digest)
        # Only an unposted rejection is safely ignorable. No inference about
        # admission use from cancellation, reversal, refund or free-form text.
        if row.status == "cancelled" and row.approved_by is None and row.posted_at is None:
            continue
        require(row.status == "approved" and row.posted_at and row.id in expected)
        captured = datetime.fromisoformat(row.transaction_at)
        require(captured.utcoffset() is not None and start <= captured < end)
        a = expected.pop(row.id)
        require(a.reference_digest == digest and marker["staff"] == a.staff_id)
        for field, value in (("actor", a.recorder_id), ("pool_adults", a.adults), ("pool_children", a.children)):
            require(type(marker[field]) is int and marker[field] == value)
        require(Decimal(str(row.amount)) == Decimal(a.cash_centavos) / 100)
        total += a.cash_centavos
        quantity += a.adults + a.children
        require(total <= 10_000_000_000 and quantity <= 100_000)
        # Opaque internal transaction identity, no receipt numbers or staff data.
        rid = f"accounting:daily-cash:{row.id}"
        lines = [{"line_id": f"{rid}:{kind}", "category": "chargeable_" + kind,
                  "quantity": count, "unused_refunded": 0}
                 for kind, count in (("adult", a.adults), ("child", a.children)) if count]
        receipts.append(dict(receipt_id=rid, lines=lines, gross_centavos=a.cash_centavos,
                             discount_centavos=0, cash_received=a.cash_centavos, online_received=0,
                             cash_refunded=0, online_refunded=0, status="settled"))
    require(not expected)
    return dict(source="accounting_admission_receipts", window_key=key, starts_at=start.isoformat(),
                ends_at=end.isoformat(), fetched_at=proof.fetched_at.astimezone(timezone.utc).isoformat(),
                mapping_revision=proof.mapping_revision, complete=True, receipts=receipts)
