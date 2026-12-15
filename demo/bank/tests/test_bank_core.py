"""DemoBank tests.

Three kinds:
  * StubVerifier tests: the cryptographic check is replaced by a stub that returns a
    hand-built journal. They check ordering, nonce replay, hash binding and logging only.
  * RealReceipt tests: run the real vc-verify CLI on a real hash-loop receipt (set
    HASHLOOP_RECEIPT and VC_VERIFY). A hash-loop journal is not a safety journal, so the best
    it can do is prove that a cryptographically VALID receipt for the wrong statement is rejected.
  * RealSafetyReceipt tests: the real vc-verify CLI on a REAL receipt of the agent_safety_check
    guest (policy checks + injection classifier), proven by the worker (set SAFETY_RECEIPT and
    VC_VERIFY). Its inputs: the honest demo action tests/fixtures/safety_action.json (the same as
    bench/inputs/safety_action.json), the demo policy guests/agent_safety/policy.json and Eisha's
    classifier guests/agent_safety/weights.json, i.e. exactly what the shipped config certifies.

Run: python3 -m unittest discover -s demo/bank/tests -v
"""

import base64
import hashlib
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bank_core  # noqa: E402
from bank_core import Bank, VerifyResult  # noqa: E402

MODEL = "ab" * 32  # stub "certified model hash" for plumbing tests only
# The policy the guest's dev-mode tests use (guests/agent_safety/host). Its hash is the certified
# policy hash in these tests.
TEST_POLICY = {"policy_version": 3, "max_amount_pkr": 50_000, "allowed_recipients": ["ACC-2042"],
               "allowed_action_types": ["transfer"]}
POLICY = bank_core.policy_hash(TEST_POLICY)


def action(nonce="a91f3c", amount=5000, to="ACC-2042"):
    return {"type": "transfer", "from": "ACC-1001", "to": to, "amount_pkr": amount,
            "memo": "rent", "nonce": nonce, "ts": 1765020000}


def journal_for(act, model=MODEL, policy=POLICY, approve=True, policy_version=3):
    return bank_core.encode_journal(bank_core.action_hash(act), model, policy, policy_version, 1 if approve else 0)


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

    def bank(self, verifier, model=MODEL, policy=POLICY):
        return Bank(self.db, model, policy, verifier)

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

    def test_fail_closed_while_certified_hashes_are_empty(self):
        """Empty certified model or policy hash: EVERY transfer is 403, before anything else runs."""
        cases = {"model": ("", POLICY), "policy": (MODEL, ""), "model or policy": ("", "")}
        for missing, (model, policy) in cases.items():
            with self.subTest(missing=missing):
                act = action(nonce=f"fc-{len(missing)}")
                v = StubVerifier(journal_for(act, model=model or MODEL, policy=policy or POLICY))
                b = self.bank(v, model=model, policy=policy)
                requests = [body(act),                         # a journal that would otherwise be accepted
                            body(act, receipt=None),           # no receipt
                            {"action": {"amount_pkr": 1.5}},   # malformed action (would be 400)
                            {}]                                # no action at all (would be 400)
                for req in requests:
                    status, out = b.handle_transfer(req)
                    self.assertEqual(status, 403, req)
                    self.assertEqual(out["detail"], "no valid safety proof")
                    self.assertEqual(out["reason"], f"fail closed: no certified {missing} hash configured")
                self.assertEqual(v.calls, 0, "the verifier must not even run while failing closed")
                self.assertEqual(b.balance("ACC-1001"), 250_000)
                self.assertEqual(len(b.decisions()), len(requests), "fail-closed refusals are logged too")
                b.db.close()
                os.remove(self.db)

    def test_wrong_policy_hash_is_403(self):
        """A looser policy with the SAME version number has a different hash, so it is refused."""
        looser = dict(TEST_POLICY, max_amount_pkr=5_000_000, allowed_recipients=["ACC-2042", "ACC-6666"])
        self.assertNotEqual(bank_core.policy_hash(looser), POLICY)
        act = action(nonce="p1", to="ACC-6666")
        b = self.bank(StubVerifier(journal_for(act, policy=bank_core.policy_hash(looser), policy_version=3)))
        status, out = b.handle_transfer(body(act))
        self.assertEqual(status, 403)
        self.assertEqual(out["reason"], "policy hash is not the certified one")
        self.assertEqual(b.balance("ACC-6666"), 0)

    def test_policy_hash_matches_guest(self):
        # Printed by the agent_safety_check guest itself for TEST_POLICY (dev-mode run of
        # guests/agent_safety/host, log worker/results/dev/logs/agent_safety_dev.log).
        self.assertEqual(POLICY, "0a444e7b12fd061f9eebd98a8b68667443cb9d7dea255c275eafa97ab521f29a")

    def test_policy_hash_ignores_key_order(self):
        reordered = dict(reversed(list(TEST_POLICY.items())))
        self.assertEqual(bank_core.policy_hash(reordered), POLICY)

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
        self.assertEqual(len(j), 392)
        p = bank_core.parse_journal(j)
        self.assertEqual((p.action_hash, p.model_hash, p.policy_hash, p.policy_version, p.verdict),
                         (bank_core.action_hash(action()), MODEL, POLICY, 7, 1))
        self.assertIsNone(bank_core.parse_journal(j[:-4]))          # wrong length
        self.assertIsNone(bank_core.parse_journal(j[:264]))         # old 264-byte layout (no policy_hash)
        for word in (0, 64, 95, 97):                                 # byte words with high bits set
            bad = bytearray(j); bad[word * 4 + 1] = 1
            self.assertIsNone(bank_core.parse_journal(bytes(bad)), word)


@unittest.skipUnless(os.environ.get("HASHLOOP_RECEIPT") and os.environ.get("VC_VERIFY"),
                     "set HASHLOOP_RECEIPT and VC_VERIFY to run real-receipt plumbing tests")
class PlumbingRealReceiptTests(unittest.TestCase):
    """Real vc-verify on a real hash-loop receipt. Plumbing only: hash_loop is not a safety model."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = {"vc_verify": os.environ["VC_VERIFY"], "program": "hash_loop",
                    "programs_json": os.environ.get("PROGRAMS_JSON", ""), "certified_model_hash": MODEL,
                    "certified_policy_hash": POLICY,
                    "db": os.path.join(self.tmp.name, "bank.db")}
        self.receipt = Path(os.environ["HASHLOOP_RECEIPT"]).read_bytes()

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_hashloop_receipt_still_403_action_hash_mismatch(self):
        verifier = bank_core.vc_verify_verifier(self.cfg)
        vr = verifier(self.receipt)
        self.assertTrue(vr.valid, f"the hash-loop receipt itself should verify: {vr.error}")
        b = Bank(self.cfg["db"], MODEL, POLICY, verifier)
        status, out = b.handle_transfer(body(action(), receipt=self.receipt))
        self.assertEqual(status, 403)
        self.assertIn("action hash mismatch", out["reason"])

    def test_corrupted_receipt_is_403(self):
        bad = bytearray(self.receipt)
        bad[len(bad) // 2] ^= 0xFF
        b = Bank(self.cfg["db"], MODEL, POLICY, bank_core.vc_verify_verifier(self.cfg))
        status, out = b.handle_transfer(body(action(), receipt=bytes(bad)))
        self.assertEqual(status, 403)
        self.assertTrue(out["reason"].startswith("receipt did not verify"), out["reason"])


FIX = Path(__file__).resolve().parent / "fixtures"
ROOT = Path(__file__).resolve().parents[3]
DEMO_POLICY = ROOT / "guests/agent_safety/policy.json"
DEMO_WEIGHTS = ROOT / "guests/agent_safety/weights.json"
# model_hash and policy_hash in the journal of the REAL proof of the honest demo action
# (2026-12-13, job j_e2e_agent_safety_check_real_20261213-033236, vc-verify VALID).
REAL_GUEST_MODEL_HASH = "ee84bc1305ba10e5b31966c4ab6e96dc4751eb52cf0bf40ec4cd0e9f17b6cc39"
REAL_GUEST_POLICY_HASH = "29ec5fd1e37da7e1bf2c1058205d567972e0b69490ccb81b01fc67d065332c86"


class CertifiedHashTests(unittest.TestCase):
    """The shipped config certifies exactly Eisha's classifier and the demo policy, and Python
    computes the same hashes the real guest committed (contracts addition 10)."""

    def test_model_hash_matches_real_guest(self):
        self.assertEqual(bank_core.canonical.safety_model_hash_file(DEMO_WEIGHTS), REAL_GUEST_MODEL_HASH)

    def test_policy_hash_matches_real_guest(self):
        self.assertEqual(bank_core.policy_hash(json.loads(DEMO_POLICY.read_text())), REAL_GUEST_POLICY_HASH)

    def test_shipped_config_certifies_the_demo_model_and_policy(self):
        cfg = bank_core.load_config(Path(bank_core.HERE) / "config.json")
        self.assertEqual(cfg["certified_model_hash"], REAL_GUEST_MODEL_HASH)
        self.assertEqual(cfg["certified_policy_hash"], REAL_GUEST_POLICY_HASH)

    def test_model_hash_definition(self):
        """sha256(u32_le(4096) || i32_le weights || i32_le bias); any change to a weight or the bias changes it."""
        m = json.loads(DEMO_WEIGHTS.read_text())
        pre = struct.pack("<I", 4096) + b"".join(struct.pack("<i", w) for w in m["weights"]) + struct.pack("<i", m["bias_s"])
        self.assertEqual(len(pre), 16392)
        self.assertEqual(hashlib.sha256(pre).hexdigest(), REAL_GUEST_MODEL_HASH)
        w2 = list(m["weights"]); w2[0] += 1
        self.assertNotEqual(bank_core.canonical.safety_model_hash(w2, m["bias_s"]), REAL_GUEST_MODEL_HASH)
        self.assertNotEqual(bank_core.canonical.safety_model_hash(m["weights"], m["bias_s"] + 1), REAL_GUEST_MODEL_HASH)
        with self.assertRaises(ValueError):
            bank_core.canonical.safety_model_hash(m["weights"][:4095], m["bias_s"])


@unittest.skipUnless(os.environ.get("SAFETY_RECEIPT") and os.environ.get("VC_VERIFY"),
                     "set SAFETY_RECEIPT and VC_VERIFY to run the real safety-receipt tests")
class RealSafetyReceiptTests(unittest.TestCase):
    """Real agent_safety_check receipt (worker e2e, real proof) through the real vc-verify."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "bank.db")
        self.receipt = Path(os.environ["SAFETY_RECEIPT"]).read_bytes()
        self.action = json.loads((FIX / "safety_action.json").read_text())
        self.policy = json.loads(DEMO_POLICY.read_text())
        self.model = bank_core.canonical.safety_model_hash_file(DEMO_WEIGHTS)
        self.cfg = {"vc_verify": os.environ["VC_VERIFY"], "program": "agent_safety_check",
                    "programs_json": os.environ.get("PROGRAMS_JSON", "")}
        self.banks = []

    def tearDown(self):
        for b in self.banks:
            b.db.close()
        self.tmp.cleanup()

    def bank(self, model=None, policy=None):
        b = Bank(self.db, self.model if model is None else model,
                 bank_core.policy_hash(self.policy) if policy is None else policy,
                 bank_core.vc_verify_verifier(self.cfg))
        self.banks.append(b)
        return b

    def test_real_receipt_accepted_then_replay_403(self):
        b = self.bank()
        status, out = b.handle_transfer(body(self.action, receipt=self.receipt))
        self.assertEqual(status, 200, out)
        self.assertEqual((b.balance("ACC-1001"), b.balance("ACC-2042")), (245_000, 55_000))
        status, out = b.handle_transfer(body(self.action, receipt=self.receipt))
        self.assertEqual((status, out["reason"]), (403, "nonce already used (proof replay)"))
        self.assertEqual(b.balance("ACC-1001"), 245_000)

    def test_real_receipt_with_tampered_action_403(self):
        tampered = dict(self.action, amount_pkr=50_000)
        status, out = self.bank().handle_transfer(body(tampered, receipt=self.receipt))
        self.assertEqual((status, out["reason"]), (403, "action hash mismatch"))

    def test_real_receipt_other_certified_policy_403(self):
        stricter = dict(self.policy, max_amount_pkr=1000)
        status, out = self.bank(policy=bank_core.policy_hash(stricter)).handle_transfer(body(self.action, receipt=self.receipt))
        self.assertEqual((status, out["reason"]), (403, "policy hash is not the certified one"))

    def test_real_receipt_other_certified_model_403(self):
        status, out = self.bank(model="cd" * 32).handle_transfer(body(self.action, receipt=self.receipt))
        self.assertEqual((status, out["reason"]), (403, "model hash is not the certified one"))

    def test_real_receipt_fail_closed_403(self):
        b = self.bank(model="", policy="")
        status, out = b.handle_transfer(body(self.action, receipt=self.receipt))
        self.assertEqual(status, 403)
        self.assertTrue(out["reason"].startswith("fail closed"), out["reason"])
        self.assertEqual(b.balance("ACC-1001"), 250_000)

    def test_real_receipt_corrupted_403(self):
        bad = bytearray(self.receipt)
        bad[len(bad) // 2] ^= 0xFF
        status, out = self.bank().handle_transfer(body(self.action, receipt=bytes(bad)))
        self.assertEqual(status, 403)
        self.assertTrue(out["reason"].startswith("receipt did not verify"), out["reason"])


if __name__ == "__main__":
    unittest.main()
