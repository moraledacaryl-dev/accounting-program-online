"""Typed first-entry and closed-day proof contract. Unmounted until durable source integration.

These objects must be created from authenticated, independently reviewed
canonical Accounting evidence. This module does not verify a document upload,
grant permissions, persist a certificate, or accept data from HTTP clients.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import json
import re

from app.services.pool_receipt_evidence import Approval, ClosedDay, require, snapshot


def _aware(value):
    require(isinstance(value, datetime) and value.utcoffset() is not None)


def _digest(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value))
    return value


def _serialize(value):
    if type(value) is Decimal:
        return str(value)
    if type(value) in (date, datetime):
        return value.isoformat()
    raise TypeError("Unsupported proof value")


def _hash(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                             default=_serialize, allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class FirstEntry:
    approval: Approval
    first_entry_at: datetime
    recorded_at: datetime
    approved_at: datetime
    first_entry_evidence_digest: str


@dataclass(frozen=True)
class CloseEvidence:
    """Source adapters must validate actual evidence before supplying digests.

    Distinguish receipt completeness, drawer review, excluded online/mixed
    channels, and adjustments. An arbitrary digest or owner declaration is
    NOT a trusted evidence source; this object is never a browser input.
    """
    receipt_register_digest: str
    drawer_review_digest: str
    excluded_tender_review_digest: str
    adjustments_review_digest: str


@dataclass(frozen=True)
class PoolDayCertificate:
    business_date: date
    window: tuple[str, datetime, datetime]
    mapping_revision: str
    account_id: int
    account_code: str
    taxonomy_id: int
    owner_id: int
    certified_at: datetime
    entries: tuple[FirstEntry, ...]
    evidence: CloseEvidence
    source_rows_digest: str
    settled_receipts_digest: str
    supersedes: str | None = None

    @property
    def digest(self):
        return _hash(asdict(self))


# Includes all scoped rows, even unposted cancellations. A later insertion,
# reversal or amendment invalidates the close rather than silently carrying
# old totals forward. No document or user information leaves Accounting.
_ROW_FIELDS = (
    "id", "external_source", "external_id", "financial_account_id",
    "transaction_date", "transaction_at", "direction", "payment_method",
    "status", "is_reversed", "reversed_from_id", "posted_at", "approved_by",
    "reference_no", "amount", "module", "category", "subcategory", "level3_item",
    "linked_record_type", "linked_record_id", "receivable_id", "payable_id",
    "created_by", "notes",
)


def rows_digest(rows):
    require(len(rows) <= 1000)
    ids = [r.id for r, _ in rows]
    require(all(type(i) is int and i > 0 for i in ids) and len(ids) == len(set(ids)))
    return _hash([dict(fields={key: getattr(row, key) for key in _ROW_FIELDS}, marker=marker)
                  for row, marker in sorted(rows, key=lambda pair: pair[0].id)])


def _entries(entries, rows, window, owner_id, certified_at):
    key, start, end = window
    require(type(owner_id) is int and owner_id > 0)
    for t in (start, end, certified_at):
        _aware(t)
    require(start < end <= certified_at)
    by_id = {row.id: row for row, _ in rows}
    require(type(entries) is tuple and len(entries) <= 1000)
    ids = set()
    for entry in entries:
        require(isinstance(entry, FirstEntry) and isinstance(entry.approval, Approval))
        a = entry.approval
        require(a.transaction_id not in ids and a.transaction_id in by_id)
        require(a.window_key == key and a.recorder_id != owner_id)
        row = by_id[a.transaction_id]
        captured = datetime.fromisoformat(row.transaction_at)
        for t in (entry.first_entry_at, entry.recorded_at, entry.approved_at, captured):
            _aware(t)
        require(start <= entry.first_entry_at < end)
        require(start <= entry.recorded_at < end and captured == entry.recorded_at)
        require(max(entry.first_entry_at, entry.recorded_at) <= entry.approved_at <= certified_at)
        _digest(entry.first_entry_evidence_digest)
        ids.add(a.transaction_id)
    return tuple(e.approval for e in entries)


def _close_proof(cert, rows, now):
    require(isinstance(cert, PoolDayCertificate) and isinstance(cert.evidence, CloseEvidence))
    _aware(now)
    require(cert.certified_at <= now)
    for d in asdict(cert.evidence).values():
        _digest(d)
    if cert.supersedes is not None:
        _digest(cert.supersedes)
    approvals = _entries(cert.entries, rows, cert.window, cert.owner_id, cert.certified_at)
    proof = ClosedDay(cert.business_date, (cert.window,), cert.mapping_revision,
                      cert.account_id, cert.account_code, cert.taxonomy_id, now,
                      True, approvals, unresolved_adjustments=False)
    return proof


def issue_certificate(*, business_date, window, mapping_revision, account_id,
                      account_code, taxonomy_id, owner_id, certified_at, entries,
                      evidence, rows, supersedes=None):
    """Called only after server-authenticated independent review and evidence verification.

    This constructs the immutable content to persist transactionally. A later
    version may reference the prior digest. It does not itself certify external
    evidence or enforce append-only DB semantics.
    """
    rows = tuple(rows)
    cert = PoolDayCertificate(business_date, window, mapping_revision, account_id,
                              account_code, taxonomy_id, owner_id, certified_at,
                              entries, evidence, rows_digest(rows), "", supersedes)
    proof = _close_proof(cert, rows, certified_at)
    result = snapshot(business_date, proof, rows, certified_at)
    return replace(cert, settled_receipts_digest=_hash(result["receipts"]))


def revalidate_certificate(cert, *, rows, evidence, current_scope, now):
    """Return fresh ClosedDay proof only for the same complete verified source.

    Caller must fetch current scope, evidence and rows in one consistent
    database snapshot, validate the named owner and first-entry attestations
    with the existing Accounting reviewer controls, and use the latest
    append-only persisted certificate. A mismatch is an unavailable source.
    """
    rows = tuple(rows)
    require(isinstance(cert, PoolDayCertificate) and evidence == cert.evidence)
    require(current_scope == (cert.business_date, cert.window, cert.mapping_revision,
                              cert.account_id, cert.account_code, cert.taxonomy_id))
    require(rows_digest(rows) == _digest(cert.source_rows_digest))
    proof = _close_proof(cert, rows, now)
    result = snapshot(cert.business_date, proof, rows, now)
    require(_hash(result["receipts"]) == _digest(cert.settled_receipts_digest))
    return proof
