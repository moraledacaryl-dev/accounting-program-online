"""Synthetic certificate tests; does not mount a route or write live data."""
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace
import unittest

from app.services.pool_receipt_evidence import Approval, MANILA, snapshot
from app.services.pool_day_certification import (
    CloseEvidence, FirstEntry, issue_certificate, revalidate_certificate,
)

DAY = date(2026, 12, 28)
START = datetime(2026, 12, 28, 8, tzinfo=MANILA)
END = START + timedelta(hours=12)
NOW = END + timedelta(minutes=2)
WINDOW = ("2026-12-28:pool", START, END)
SCOPE = (DAY, WINDOW, "fiction-pilot-1", 21, "FICT-POOL", 31)
PROOF = CloseEvidence(*[str(i)*64 for i in range(1, 5)])
DIGEST = sha256(b"FIX-42").hexdigest()
APPROVAL = Approval(42, DIGEST, 11, "101", 1, WINDOW[0], 3, 2, 72125)
ENTRY = FirstEntry(APPROVAL, START+timedelta(hours=1), START,
                   START+timedelta(hours=3), "a"*64)
MARKER = dict(actor=11, staff="101", account="pool_money", category="pool_sales",
              note="not a quantity", pool_adults=3, pool_children=2)


def row(**changes):
    fields = dict(id=42, external_source="daily_cash_staff", external_id=DIGEST,
                  financial_account_id=21, direction="in", transaction_at=START.isoformat(),
                  transaction_date=DAY.isoformat(), is_reversed=False, reversed_from_id=None,
                  status="approved", payment_method="cash", posted_at=DAY.isoformat(),
                  reference_no="FIX-42", amount=Decimal("721.25"), approved_by="fiction-owner",
                  module="cash", category="pool", subcategory="sales", level3_item=None,
                  linked_record_type=None, linked_record_id=None, receivable_id=None,
                  payable_id=None, created_by="fiction-recorder", notes="synthetic")
    return SimpleNamespace(**{**fields, **changes})


def issue(entries=(ENTRY,), rows=None, **changes):
    fields = dict(business_date=DAY, window=WINDOW, mapping_revision=SCOPE[2],
                  account_id=21, account_code="FICT-POOL", taxonomy_id=31,
                  owner_id=1, certified_at=NOW, entries=entries,
                  evidence=PROOF, rows=[(row(), MARKER)] if rows is None else rows)
    return issue_certificate(**{**fields, **changes})


def read(cert, rows=None, **changes):
    fields = dict(rows=[(row(), MARKER)] if rows is None else rows,
                  evidence=PROOF, current_scope=SCOPE, now=NOW+timedelta(minutes=30))
    proof = revalidate_certificate(cert, **{**fields, **changes})
    return snapshot(DAY, proof, fields["rows"], fields["now"])


class CertificateTests(unittest.TestCase):
    def test_fresh_fetch_does_not_change_certification_time_or_receipt(self):
        cert = issue()
        result = read(cert)
        self.assertEqual(result["receipts"][0]["cash_received"], 72125)
        self.assertEqual(cert.certified_at, NOW)
        self.assertNotEqual(result["fetched_at"], NOW.isoformat())
        self.assertEqual(cert.digest, issue().digest)

    def test_no_first_entry_inference_or_delayed_recording(self):
        for change in (dict(first_entry_at=END), dict(first_entry_at=START-timedelta(days=1)),
                       dict(recorded_at=END), dict(first_entry_at=datetime(2026,12,28,9)),
                       dict(approved_at=START), dict(first_entry_evidence_digest=""),
                       dict(approval=replace(APPROVAL, window_key="2026-12-28:other"))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                issue(entries=(replace(ENTRY, **change),))
        with self.assertRaises(ValueError):
            issue(entries=())
        with self.assertRaises(ValueError):
            issue(owner_id=11)

    def test_no_implicit_empty_certificate(self):
        with self.assertRaises(ValueError):
            read(None)
        cert = issue(entries=(), rows=[])
        self.assertEqual(read(cert, rows=[])["receipts"], [])
        with self.assertRaises(ValueError):
            read(cert)

    def test_changed_receipt_adjustment_or_late_row_invalidates_close(self):
        cert = issue()
        for rows in ([], [(row(is_reversed=True),MARKER)], [(row(amount=Decimal("722")), MARKER)],
                     [(row(notes="edited after close"), MARKER)],
                     [(row(), MARKER), (row(id=43, status="cancelled", approved_by=None, posted_at=None), MARKER)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                read(cert, rows=rows)
        with self.assertRaises(ValueError):
            read(cert, rows=[(row(), {**MARKER, "pool_children": 3})])

    def test_remapping_new_channel_evidence_or_stale_clock_fails_closed(self):
        cert = issue()
        for changes in (dict(current_scope=(*SCOPE[:2], "other-map", *SCOPE[3:])),
                        dict(evidence=replace(PROOF, excluded_tender_review_digest="b"*64)),
                        dict(now=NOW-timedelta(seconds=1))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                read(cert, **changes)
        with self.assertRaises(ValueError):
            issue(evidence=replace(PROOF, drawer_review_digest=""))

    def test_superseding_certificate_is_new_content(self):
        original = issue()
        replacement = issue(supersedes=original.digest, certified_at=NOW+timedelta(seconds=1))
        self.assertNotEqual(original.digest, replacement.digest)
        self.assertEqual(replacement.supersedes, original.digest)
        self.assertIsNone(original.supersedes)
