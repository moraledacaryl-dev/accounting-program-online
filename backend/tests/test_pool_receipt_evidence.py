"""Entirely synthetic. No Accounting app startup, external calls or postings."""
import json
import os
import unittest
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import pool_receipt_evidence as api
from app.services.pool_receipt_evidence import Approval, ClosedDay, MANILA, snapshot

DAY = date(2026, 12, 28)
START = datetime(2026, 12, 28, 8, tzinfo=MANILA)
END = START + timedelta(hours=12)
NOW = END + timedelta(minutes=2)
KEY = "2026-12-28:pool"
DIGEST = sha256(b"FIX-42").hexdigest()
APPROVAL = Approval(42, DIGEST, 11, "101", 1, KEY, 3, 2, 72125)
DAY_PROOF = ClosedDay(DAY, ((KEY, START, END),), "pilot-1", 21, "FICT-POOL", 31,
                      NOW, True, (APPROVAL,), unresolved_adjustments=False)
MARKER = dict(actor=11, staff="101", account="pool_money", category="pool_sales",
              note="99 adults + 8 children", pool_adults=3, pool_children=2)


def receipt(**changes):
    row = dict(id=42, external_source="daily_cash_staff", external_id=DIGEST, financial_account_id=21,
               direction="in", transaction_at=START.isoformat(), transaction_date=DAY.isoformat(), is_reversed=False, reversed_from_id=None,
               status="approved", payment_method="cash", posted_at=DAY.isoformat(), reference_no="FIX-42",
               amount=721.25, approved_by="fiction-owner")
    return SimpleNamespace(**{**row, **changes})


def read(proof=DAY_PROOF, rows=None):
    return snapshot(DAY, proof, rows if rows is not None else [(receipt(), MARKER)], NOW)


class EvidenceTests(unittest.TestCase):
    def test_amount_not_divisible_into_prices_and_no_private_data(self):
        evidence = read()
        paid, = evidence["receipts"]
        self.assertEqual(paid["cash_received"], 72125)
        self.assertEqual([(x["category"], x["quantity"]) for x in paid["lines"]],
                         [("chargeable_adult", 3), ("chargeable_child", 2)])
        for value in ("FIX-42", "fiction-owner", "99 adults", "staff", DIGEST):
            self.assertNotIn(value, json.dumps(evidence))

    def test_held_is_not_a_verified_zero(self):
        for proof in (None, replace(DAY_PROOF, complete_cash_only_first_entries=False),
                      replace(DAY_PROOF, unresolved_adjustments=True), replace(DAY_PROOF, windows=()),
                      replace(DAY_PROOF, windows=DAY_PROOF.windows * 2),
                      replace(DAY_PROOF, windows=((KEY, START, END + timedelta(days=1)),)),
                      replace(DAY_PROOF, fetched_at=END - timedelta(seconds=1)),
                      replace(DAY_PROOF, fetched_at=NOW + timedelta(seconds=1)),
                      replace(DAY_PROOF, approvals=(APPROVAL, APPROVAL))):
            with self.assertRaises(ValueError):
                read(proof)
        with self.assertRaises(ValueError):
            read(rows=[])
        empty = replace(DAY_PROOF, approvals=())
        self.assertEqual(read(empty, [])["receipts"], [])
        rejected = receipt(status="cancelled", approved_by=None, posted_at=None)
        self.assertEqual(read(empty, [(rejected, MARKER)])["receipts"], [])

    def test_no_partial_or_duplicate_total(self):
        for changes in (dict(status="pending_approval"), dict(status="posted"), dict(status="cancelled"),
                        dict(status="refunded"), dict(status="voided"), dict(is_reversed=True),
                        dict(reversed_from_id=4), dict(payment_method="online"), dict(reference_no="EDIT"),
                        dict(transaction_at=END.isoformat()), dict(transaction_at="2026-12-28T09:00:00"),
                        dict(amount=721.255), dict(financial_account_id=99), dict(external_source="pos"),
                        dict(transaction_date="2026-12-29"), dict(direction="out")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                read(rows=[(receipt(**changes), MARKER)])
        with self.assertRaises(ValueError):
            read(rows=[(receipt(), MARKER)] * 2)

    def test_structured_owner_check_and_review_time(self):
        audit = dict(reviewer="fiction-owner", reviewer_id=1, reviewed_at=END.isoformat())
        api._verify_review(receipt(), APPROVAL, audit, NOW)
        for change in (dict(reviewer_id=True), dict(reviewer_id=11), dict(reviewer="different"),
                       dict(reviewed_at=(START-timedelta(seconds=1)).isoformat()),
                       dict(reviewed_at=(NOW+timedelta(seconds=1)).isoformat())):
            with self.assertRaises(ValueError):
                api._verify_review(receipt(), APPROVAL, {**audit, **change}, NOW)

    def test_exact_independent_proof(self):
        for changes in (dict(owner_id=11), dict(staff_id="102"), dict(window_key=KEY+"-2"),
                        dict(cash_centavos=72126), dict(adults=4), dict(children=True),
                        dict(transaction_id=99), dict(reference_digest="other")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                read(replace(DAY_PROOF, approvals=(replace(APPROVAL, **changes),)))
        for changes in (dict(pool_adults=None), dict(pool_children=2.0), dict(staff="999"),
                        dict(account="pool_cafe"), dict(category="ice_cream_sales")):
            with self.assertRaises(ValueError):
                read(rows=[(receipt(), {**MARKER, **changes})])

    def test_private_get_only_unavailable_without_proof(self):
        app, provider = FastAPI(), Mock(return_value=None)
        app.include_router(api.private_router(lambda: SimpleNamespace(no_autoflush=nullcontext()), provider))
        path = "/pool-receipts/" + DAY.isoformat()
        with TestClient(app, client=("127.0.0.1", 1)) as client, patch.dict(os.environ, clear=True):
            self.assertEqual(client.get(path).status_code, 404)
            self.assertEqual(client.post(path).status_code, 405)
            os.environ["ACCOUNTING_POOL_RECEIPTS_ENABLED"] = "true"
            with patch.object(api, "_authorized_key", return_value="fictional"):
                self.assertEqual(client.get(path).status_code, 401)
                client.headers["X-Pool-Receipts-Key"] = "fictional"
                self.assertEqual(client.get(path, headers={"Forwarded": "fixture"}).status_code, 404)
                provider.assert_not_called()
                result = client.get(path)
                self.assertEqual(result.status_code, 503)
                self.assertIn("no-store", result.headers["cache-control"])
                self.assertNotIn("receipts", result.json())
