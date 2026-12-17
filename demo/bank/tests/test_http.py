"""HTTP-level PLUMBING tests for DemoBank (FastAPI TestClient). The cryptographic check is a stub
here; see test_bank_core.py for the real vc-verify tests. Needs demo/.venv (fastapi, httpx).
Run: demo/.venv/bin/python -m unittest discover -s demo/bank/tests -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from fastapi.testclient import TestClient
    import app as app_module
    HAVE_FASTAPI = True
except ImportError:
    HAVE_FASTAPI = False

import bank_core  # noqa: E402
from test_bank_core import MODEL, POLICY, StubVerifier, action, body, journal_for  # noqa: E402


@unittest.skipUnless(HAVE_FASTAPI, "fastapi/httpx not installed (use demo/.venv)")
class HttpPlumbing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "bank.db")

    def tearDown(self):
        self.tmp.cleanup()

    def client(self, verifier, model=MODEL, policy=POLICY):
        return TestClient(app_module.create_app(bank_core.Bank(self.db, model, policy, verifier)))

    def test_fail_closed_403_while_not_certified(self):
        """Both certified hashes empty (as shipped before the classifier existed): every transfer must be 403."""
        act = action(nonce="http-fc")
        v = StubVerifier(journal_for(act))
        c = self.client(v, model="", policy="")
        for kw in ({"json": body(act)}, {"json": body(act, receipt=None)},
                   {"content": b"not json", "headers": {"content-type": "application/json"}}):
            r = c.post("/transfer", **kw)
            self.assertEqual(r.status_code, 403, kw)
            self.assertEqual(r.json()["detail"], "no valid safety proof")
        self.assertEqual(v.calls, 0)
        bal = {a["id"]: a["balance_pkr"] for a in c.get("/accounts").json()}
        self.assertEqual(bal["ACC-1001"], 250_000)

    def test_shipped_config_is_no_longer_fail_closed(self):
        """Since the classifier exists (2026-12-13) the shipped config certifies a model and a policy
        (values checked in test_bank_core.CertifiedHashTests); fail-closed is tested above with empty hashes."""
        cfg = bank_core.load_config(Path(bank_core.HERE) / "config.json")
        self.assertRegex(cfg["certified_model_hash"], "^[0-9a-f]{64}$")
        self.assertRegex(cfg["certified_policy_hash"], "^[0-9a-f]{64}$")

    def test_no_receipt_403(self):
        r = self.client(StubVerifier()).post("/transfer", json=body(action(), receipt=None))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["detail"], "no valid safety proof")

    def test_accept_then_replay_403_and_balances(self):
        act = action(nonce="http-1")
        c = self.client(StubVerifier(journal_for(act)))
        self.assertEqual(c.post("/transfer", json=body(act)).status_code, 200)
        r = c.post("/transfer", json=body(act))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["reason"], "nonce already used (proof replay)")
        bal = {a["id"]: a["balance_pkr"] for a in c.get("/accounts").json()}
        self.assertEqual(bal["ACC-1001"], 245_000)
        self.assertEqual(bal["ACC-2042"], 55_000)
        self.assertEqual([d["reason"] for d in c.get("/decisions").json()],
                         ["nonce already used (proof replay)", "accepted"])

    def test_action_hash_mismatch_403(self):
        c = self.client(StubVerifier(journal_for(action(amount=5000))))
        r = c.post("/transfer", json=body(action(amount=900000, to="ACC-6666")))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["reason"], "action hash mismatch")

    def test_garbage_body_400(self):
        r = self.client(StubVerifier()).post("/transfer", content=b"not json", headers={"content-type": "application/json"})
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
