"""DemoBank tests. ALL OF THESE ARE PLUMBING TESTS: they check the bank's decision code paths.
None of them uses a real safety-classifier proof (that guest does not exist yet).

Two kinds:
  * StubVerifier tests: the cryptographic check is replaced by a stub that returns a
    hand-built journal. They check ordering, nonce replay, hash binding and logging only.
  * RealReceipt tests: run the real vc-verify CLI on a real hash-loop receipt (set
    HASHLOOP_RECEIPT and VC_VERIFY). A hash-loop journal is not a safety journal, so the best
    it can do is prove that a cryptographically VALID receipt for the wrong statement is rejected.

Run: python3 -m unittest discover -s demo/bank/tests -v
"""

import base64
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bank_core  # noqa: E402
from bank_core import Bank, VerifyResult  # noqa: E402

MODEL = "ab" * 32  # stub "certified model hash" for plumbing tests only


def action(nonce="a91f3c", amount=5000, to="ACC-2042"):
    return {"type": "transfer", "from": "ACC-1001", "to": to, "amount_pkr": amount,
            "memo": "rent", "nonce": nonce, "ts": 1765020000}


def journal_for(act, model=MODEL, approve=True, policy_version=1):
    return bank_core.encode_journal(bank_core.action_hash(act), model, policy_version, 1 if approve else 0)


class StubVerifier:
    """Pretends the receipt is valid and returns the journal it was told to (plumbing only)."""

    def __init__(self, journal=b"", valid=True):
        self.journal, self.valid, self.calls = journal, valid, 0

    def __call__(self, receipt: bytes) -> VerifyResult:
        self.calls += 1
        return VerifyResult(self.valid, self.journal if self.valid else b"", "" if self.valid else "stub: invalid")


def body(act, receipt=b"stub-receipt"):
    b = {"action": act}
    if receipt is not None:
        b["receipt_b64"] = base64.b64encode(receipt).decode()
    return b


class PlumbingStubVerifierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "bank.db")

    def tearDown(self):
        self.tmp.cleanup()

    def bank(self, verifier, model=MODEL):
        return Bank(self.db, model, verifier)

    def test_no_receipt_is_403(self):
        v = StubVerifier()
        b = self.bank(v)
        status, out = b.handle_transfer(body(action(), receipt=None))
        self.assertEqual(status, 403)
        self.assertEqual(out["detail"], "no valid safety proof")
        self.assertEqual(v.calls, 0, "verifier must not even be called without a receipt")
        self.assertEqual(b.balance("ACC-1001"), 250_000)
        self.assertEqual(b.decisions()[0]["reason"], "no receipt")

    def test_reused_nonce_is_403(self):
        act = action(nonce="n-1")
        b = self.bank(StubVerifier(journal_for(act)))
        self.assertEqual(b.handle_transfer(body(act))[0], 200)
        self.assertEqual(b.balance("ACC-1001"), 245_000)
        status, out = b.handle_transfer(body(act))  # same proof, same action, replayed
        self.assertEqual(status, 403)
        self.assertEqual(out["reason"], "nonce already used (proof replay)")
        self.assertEqual(b.balance("ACC-1001"), 245_000, "money must move only once")

    def test_action_hash_mismatch_is_403(self):
        signed = action(amount=5000)
        tampered = action(amount=500000, to="ACC-6666")  # agent sends a different action than was checked
        b = self.bank(StubVerifier(journal_for(signed)))
        status, out = b.handle_transfer(body(tampered))
        self.assertEqual(status, 403)
        self.assertEqual(out["reason"], "action hash mismatch")
        self.assertEqual(b.balance("ACC-6666"), 0)

    def test_invalid_receipt_is_403(self):
        b = self.bank(StubVerifier(valid=False))
        status, out = b.handle_transfer(body(action()))
        self.assertEqual(status, 403)
        self.assertTrue(out["reason"].startswith("receipt did not verify"))

    def test_empty_certified_model_hash_rejects_everything(self):
        act = action()
        b = self.bank(StubVerifier(journal_for(act)), model="")
        status, out = b.handle_transfer(body(act))
        self.assertEqual(status, 403)
        self.assertEqual(out["reason"], "no certified model hash configured")

    def test_wrong_model_and_reject_verdict_are_403(self):
        act = action(nonce="m1")
        b = self.bank(StubVerifier(journal_for(act, model="cd" * 32)))
        self.assertEqual(b.handle_transfer(body(act))[1]["reason"], "model hash is not the certified one")
        act2 = action(nonce="m2")
        b2 = self.bank(StubVerifier(journal_for(act2, approve=False)))
        self.assertEqual(b2.handle_transfer(body(act2))[1]["reason"], "verdict is not approve")

    def test_every_decision_is_logged(self):
        act = action(nonce="log-1")
        b = self.bank(StubVerifier(journal_for(act)))
        b.handle_transfer(body(act, receipt=None))
        b.handle_transfer(body(act))
        b.handle_transfer(body(act))
        reasons = [d["reason"] for d in reversed(b.decisions())]
        self.assertEqual(reasons, ["no receipt", "accepted", "nonce already used (proof replay)"])

    def test_canonical_hash_ignores_key_order(self):
        a = action()
        reordered = dict(reversed(list(a.items())))
        self.assertEqual(bank_core.action_hash(a), bank_core.action_hash(reordered))
        expected = hashlib.sha256(json.dumps(a, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(bank_core.action_hash(a), expected)

    def test_float_in_action_is_400(self):
        act = action()
        act["amount_pkr"] = 5000.0
        b = self.bank(StubVerifier(journal_for(action())))
        status, out = b.handle_transfer(body(act))
        self.assertEqual(status, 400)
        self.assertIn("floats are not allowed", out["reason"])

    def test_journal_layout_roundtrip_and_strictness(self):
        j = journal_for(action(), policy_version=7)
        self.assertEqual(len(j), 264)
        p = bank_core.parse_journal(j)
        self.assertEqual((p.action_hash, p.model_hash, p.policy_version, p.verdict), (bank_core.action_hash(action()), MODEL, 7, 1))
        self.assertIsNone(bank_core.parse_journal(j[:-4]))          # wrong length
        bad = bytearray(j); bad[1] = 1                               # byte word with high bits set
        self.assertIsNone(bank_core.parse_journal(bytes(bad)))


@unittest.skipUnless(os.environ.get("HASHLOOP_RECEIPT") and os.environ.get("VC_VERIFY"),
                     "set HASHLOOP_RECEIPT and VC_VERIFY to run real-receipt plumbing tests")
class PlumbingRealReceiptTests(unittest.TestCase):
    """Real vc-verify on a real hash-loop receipt. Plumbing only: hash_loop is not a safety model."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = {"vc_verify": os.environ["VC_VERIFY"], "program": "hash_loop",
                    "programs_json": os.environ.get("PROGRAMS_JSON", ""), "certified_model_hash": MODEL,
                    "db": os.path.join(self.tmp.name, "bank.db")}
        self.receipt = Path(os.environ["HASHLOOP_RECEIPT"]).read_bytes()

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_hashloop_receipt_still_403_action_hash_mismatch(self):
        verifier = bank_core.vc_verify_verifier(self.cfg)
        vr = verifier(self.receipt)
        self.assertTrue(vr.valid, f"the hash-loop receipt itself should verify: {vr.error}")
        b = Bank(self.cfg["db"], MODEL, verifier)
        status, out = b.handle_transfer(body(action(), receipt=self.receipt))
        self.assertEqual(status, 403)
        self.assertIn("action hash mismatch", out["reason"])

    def test_corrupted_receipt_is_403(self):
        bad = bytearray(self.receipt)
        bad[len(bad) // 2] ^= 0xFF
        b = Bank(self.cfg["db"], MODEL, bank_core.vc_verify_verifier(self.cfg))
        status, out = b.handle_transfer(body(action(), receipt=bytes(bad)))
        self.assertEqual(status, 403)
        self.assertTrue(out["reason"].startswith("receipt did not verify"), out["reason"])


if __name__ == "__main__":
    unittest.main()
