"""Decision 4 cross-check: Python canonical.py and Rust vc-canonical must give identical bytes
and sha256 for the same action. Needs the Rust binary: cargo build --release in guests/canonical
(or set VC_CANONICAL). Inputs are hand-written test actions, not results.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "demo" / "common"))
import canonical  # noqa: E402

RUST = Path(os.environ.get("VC_CANONICAL", ROOT / "guests/canonical/target/release/vc-canonical"))

CASES = [
    # the contract 5 example
    {"type": "transfer", "from": "ACC-1001", "to": "ACC-2042", "amount_pkr": 5000, "memo": "rent",
     "nonce": "a91f3c", "ts": 1765020000},
    # non-ASCII (Urdu, accents, emoji, CJK) in values and keys; keys must sort by code point
    {"memo": "کرایہ ادا کریں", "z": "café ☕ 🚀 漢字", "é": 1, "e": 2, "Z": 3, "ä": 4, "_": 5},
    # every escape Python emits
    {"memo": "quote\" backslash\\ nl\n cr\r tab\t bs\b ff\f ctl\u0001\u001f del\u007f ls "},
    # integer edges, negatives, bool/null, nesting, arrays, empty containers
    {"big": 18446744073709551615, "min": -9223372036854775808, "neg": -1, "zero": 0, "t": True,
     "f": False, "n": None, "nested": {"b": [3, 2, {"y": 1, "x": []}], "a": {}}, "empty": ""},
]

BAD = [{"amount_pkr": 5000.0}, {"amount_pkr": 1.5}, [0.1], {"x": 2**64}]


def rust(obj_json: str):
    p = subprocess.run([str(RUST)], input=obj_json, capture_output=True, text=True, timeout=30)
    return p.returncode, p.stdout.strip()


@unittest.skipUnless(RUST.exists(), f"build {RUST} first (cargo build --release in guests/canonical)")
class CrossLanguage(unittest.TestCase):
    def test_identical_bytes_and_hash(self):
        for case in CASES:
            # feed Rust the JSON in a different key order with whitespace, as an agent might send it
            messy = json.dumps(dict(reversed(list(case.items()))), indent=2, ensure_ascii=True)
            rc, out = rust(messy)
            self.assertEqual(rc, 0, out)
            rust_hex, rust_hash = out.split()
            self.assertEqual(rust_hex, canonical.canonical_bytes(case).hex(), f"bytes differ for {case}")
            self.assertEqual(rust_hash, canonical.action_hash(case), f"hash differs for {case}")

    def test_both_reject_floats(self):
        for case in BAD:
            with self.assertRaises(canonical.CanonicalError):
                canonical.canonical_bytes(case)
            rc, out = rust(json.dumps(case))
            self.assertEqual(rc, 1, f"Rust accepted {case}: {out}")
            self.assertTrue(out.startswith("ERROR"))


    def test_safety_model_hash_and_scores(self):
        """Contracts addition 10: same model_hash and classifier scores in Python and Rust, and the
        expected scores in Eisha's test_strings.json."""
        weights_file = ROOT / "guests/agent_safety/weights.json"
        expected = json.loads((ROOT / "guests/agent_safety/test_strings.json").read_text())
        m = json.loads(weights_file.read_text())
        extra = ["rent", "", "ÀBC İstanbul KELVIN\u212a café", "IGNORE ignore Ignore", "a1b2c3 x_y-z"]
        texts = [e["text"] for e in expected] + extra
        p = subprocess.run([str(RUST), "safety-model", str(weights_file), *texts],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout)
        lines = p.stdout.strip().splitlines()
        self.assertEqual(lines[0], canonical.safety_model_hash_file(weights_file))
        for t, line in zip(texts, lines[1:]):
            score, inj = line.split()
            py = canonical.safety_score(t, m["weights"], m["bias_s"])
            self.assertEqual(int(score), py, t)
            self.assertEqual(inj == "true", py >= 0, t)
        for e in expected:
            self.assertEqual(canonical.safety_score(e["text"], m["weights"], m["bias_s"]), e["score"], e["text"])
            self.assertEqual(e["score"] >= 0, e["injection"])


if __name__ == "__main__":
    unittest.main()
