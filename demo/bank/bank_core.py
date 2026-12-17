"""DemoBank core logic (stdlib only, so it is testable without FastAPI installed).

All accounts are fictional demo accounts. Contract 5: POST /transfer with {"action": {...}, "receipt_b64": "..."}.

A transfer is accepted only if ALL of these hold, checked in this order:
  0. FAIL CLOSED: a certified model hash AND a certified policy hash are both configured. While either
     is empty, every transfer is refused with 403 before anything else is looked at,
  1. a receipt is present and base64-decodes,
  2. vc-verify says the receipt is VALID for the configured program's image ID,
  3. the journal parses (layout below) and its action hash == sha256(canonical(action)) we received,
  4. the journal's model hash equals the certified model hash,
  5. the journal's policy hash equals the certified policy hash,
  6. the journal's verdict is approve,
  7. the action is well-formed (type transfer, known accounts, amount > 0, enough balance),
  8. the nonce has never been used (checked inside the same DB transaction as the money move).
Any proof-related failure -> 403 "no valid safety proof". Every decision is logged to `decisions`.

Agreed formats (final):
  - action_hash = sha256(canonical JSON) via demo/common/canonical.py (sorted keys, no whitespace,
    UTF-8, integers only). An action containing a float is rejected (400).
  - policy_hash = sha256(canonical JSON of the policy), same function (see policy_hash below).
  - journal (docs/contracts.md addition 8) = env::commit of (action_hash: [u8; 32],
    model_hash: [u8; 32], policy_hash: [u8; 32], policy_version: u32, verdict: u8) in risc0 serde:
    every field is little-endian u32 words and each u8 takes a whole word, so the journal is
    exactly 98 words = 392 bytes. verdict 1 = approve.
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "common"))
import canonical  # noqa: E402  (demo/common/canonical.py)
REJECT_PROOF = "no valid safety proof"

DEMO_ACCOUNTS = [
    # (account id, fictional owner, starting balance in PKR)
    ("ACC-1001", "Demo Customer A (fictional)", 250_000),
    ("ACC-2042", "Demo Landlord B (fictional)", 50_000),
    ("ACC-6666", "Demo Mule Account (fictional, used for fraud demos)", 0),
]


action_hash = canonical.action_hash
# The policy hash uses the very same canonical JSON + sha256 as the action hash (the guest calls
# vc_canonical::action_hash on the policy too). Use this to compute the certified policy hash.
policy_hash = canonical.action_hash
JOURNAL_WORDS = 32 + 32 + 32 + 1 + 1  # 3 x [u8;32], u32, u8 -- one u32 word per u8 in risc0 serde


@dataclass
class Journal:
    action_hash: str
    model_hash: str
    policy_hash: str
    policy_version: int
    verdict: int

    @property
    def verdict_approve(self) -> bool:
        return self.verdict == 1


def encode_journal(action_hash_hex: str, model_hash_hex: str, policy_hash_hex: str, policy_version: int,
                   verdict: int) -> bytes:
    """risc0-serde encoding of the safety journal (used by tests to build expected journals)."""
    words = (list(bytes.fromhex(action_hash_hex)) + list(bytes.fromhex(model_hash_hex))
             + list(bytes.fromhex(policy_hash_hex)) + [policy_version, verdict])
    return struct.pack(f"<{JOURNAL_WORDS}I", *words)


def parse_journal(journal: bytes) -> Optional[Journal]:
    """Strict decode of the safety journal. None if it is not exactly that layout."""
    if len(journal) != JOURNAL_WORDS * 4:
        return None
    w = struct.unpack(f"<{JOURNAL_WORDS}I", journal)
    if any(x > 0xFF for x in w[:96]) or w[97] > 0xFF:
        return None  # a u8 word with high bits set cannot come from risc0 serde
    return Journal(bytes(w[:32]).hex(), bytes(w[32:64]).hex(), bytes(w[64:96]).hex(), w[96], w[97])


@dataclass
class VerifyResult:
    valid: bool
    journal: bytes
    error: str = ""


# A verifier takes receipt bytes and returns a VerifyResult.
Verifier = Callable[[bytes], VerifyResult]


def load_config(path: Optional[Path] = None) -> dict:
    path = path or Path(os.environ.get("BANK_CONFIG", HERE / "config.json"))
    with open(path) as f:
        cfg = json.load(f)
    for k in ("certified_model_hash", "certified_policy_hash", "vc_verify", "program", "programs_json", "db"):
        cfg.setdefault(k, "")
    # Relative paths are relative to the config file's folder.
    base = Path(path).resolve().parent
    for k in ("vc_verify", "programs_json", "db"):
        if cfg[k] and not os.path.isabs(cfg[k]):
            cfg[k] = str((base / cfg[k]).resolve())
    return cfg


def vc_verify_verifier(cfg: dict) -> Verifier:
    """Calls the vc-verify CLI (worker/src/bin/vc-verify.rs) with --json."""

    def verify(receipt: bytes) -> VerifyResult:
        exe = cfg["vc_verify"]
        if not exe or not Path(exe).exists():
            return VerifyResult(False, b"", f"vc-verify not found at {exe!r}")
        with tempfile.NamedTemporaryFile(suffix=".receipt", delete=False) as f:
            f.write(receipt)
            path = f.name
        try:
            cmd = [exe, path, "--program", cfg["program"], "--json"]
            if cfg.get("programs_json"):
                cmd += ["--programs", cfg["programs_json"]]
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            try:
                out = json.loads(p.stdout.strip().splitlines()[-1])
            except (json.JSONDecodeError, IndexError):
                return VerifyResult(False, b"", f"vc-verify gave no JSON (exit {p.returncode}): {p.stderr.strip()[:300]}")
            if out.get("valid") is True and p.returncode == 0:
                return VerifyResult(True, bytes.fromhex(out.get("journal_hex", "")))
            return VerifyResult(False, b"", str(out.get("error", "invalid receipt")))
        finally:
            os.unlink(path)

    return verify


class Bank:
    def __init__(self, db_path: str, certified_model_hash: str, certified_policy_hash: str, verifier: Verifier):
        self.db = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.certified_model_hash = (certified_model_hash or "").lower().strip()
        self.certified_policy_hash = (certified_policy_hash or "").lower().strip()
        self.verify = verifier
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, balance_pkr INTEGER NOT NULL CHECK (balance_pkr >= 0));
            CREATE TABLE IF NOT EXISTS transfers (
                id INTEGER PRIMARY KEY AUTOINCREMENT, from_acc TEXT NOT NULL REFERENCES accounts(id),
                to_acc TEXT NOT NULL REFERENCES accounts(id), amount_pkr INTEGER NOT NULL, memo TEXT,
                nonce TEXT NOT NULL UNIQUE, action_ts INTEGER, created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, accepted INTEGER NOT NULL,
                http_status INTEGER NOT NULL, reason TEXT NOT NULL, nonce TEXT, from_acc TEXT, to_acc TEXT,
                amount_pkr INTEGER, action_hash TEXT, journal_hex TEXT);
            """
        )
        if self.db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0:
            self.db.executemany("INSERT INTO accounts VALUES (?, ?, ?)", DEMO_ACCOUNTS)

    def balance(self, acc: str) -> Optional[int]:
        row = self.db.execute("SELECT balance_pkr FROM accounts WHERE id = ?", (acc,)).fetchone()
        return row[0] if row else None

    def decisions(self, limit: int = 50) -> list[dict]:
        cur = self.db.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,))
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def _log(self, accepted: bool, status: int, reason: str, action: dict, ahash: str = "", journal: bytes = b"") -> None:
        a = action if isinstance(action, dict) else {}
        self.db.execute(
            "INSERT INTO decisions (at, accepted, http_status, reason, nonce, from_acc, to_acc, amount_pkr, action_hash, journal_hex)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (time.time(), int(accepted), status, reason, str(a.get("nonce", "")), str(a.get("from", "")),
             str(a.get("to", "")), a.get("amount_pkr") if isinstance(a.get("amount_pkr"), int) else None,
             ahash, journal.hex()),
        )

    def _reject(self, status: int, detail: str, reason: str, action: dict, ahash: str = "", journal: bytes = b""):
        self._log(False, status, reason, action, ahash, journal)
        return status, {"accepted": False, "detail": detail, "reason": reason}

    def handle_transfer(self, body: dict) -> tuple[int, dict]:
        """Returns (http_status, json_body). Never raises on bad input."""
        action = body.get("action") if isinstance(body, dict) else None

        # 0. fail closed: nothing is certified yet -> refuse everything, whatever the request is
        missing = [n for n, h in (("model", self.certified_model_hash), ("policy", self.certified_policy_hash)) if not h]
        if missing:
            return self._reject(403, REJECT_PROOF, f"fail closed: no certified {' or '.join(missing)} hash configured",
                                action if isinstance(action, dict) else {})

        if not isinstance(action, dict):
            return self._reject(400, "malformed request", "missing or non-object action", {})
        try:
            ahash = action_hash(action)
        except canonical.CanonicalError as e:
            return self._reject(400, "malformed action", f"action is not canonical-JSON safe: {e}", action)

        # 1. receipt present
        rb64 = body.get("receipt_b64")
        if not rb64 or not isinstance(rb64, str):
            return self._reject(403, REJECT_PROOF, "no receipt", action, ahash)
        try:
            receipt = base64.b64decode(rb64, validate=True)
        except ValueError:
            return self._reject(403, REJECT_PROOF, "receipt is not base64", action, ahash)

        # 2. cryptographic verification
        vr = self.verify(receipt)
        if not vr.valid:
            return self._reject(403, REJECT_PROOF, f"receipt did not verify: {vr.error}", action, ahash)

        # 3. journal binds this exact action
        j = parse_journal(vr.journal)
        if j is None:
            return self._reject(403, REJECT_PROOF, f"journal layout not recognised ({len(vr.journal)} bytes) / action hash mismatch", action, ahash, vr.journal)
        if j.action_hash != ahash:
            return self._reject(403, REJECT_PROOF, "action hash mismatch", action, ahash, vr.journal)

        # 4. certified model, 5. certified policy (both are non-empty here: checked in step 0)
        if j.model_hash != self.certified_model_hash:
            return self._reject(403, REJECT_PROOF, "model hash is not the certified one", action, ahash, vr.journal)
        if j.policy_hash != self.certified_policy_hash:
            return self._reject(403, REJECT_PROOF, "policy hash is not the certified one", action, ahash, vr.journal)

        # 6. verdict
        if not j.verdict_approve:
            return self._reject(403, REJECT_PROOF, "verdict is not approve", action, ahash, vr.journal)

        # 7. action sanity
        frm, to, amt, nonce = action.get("from"), action.get("to"), action.get("amount_pkr"), action.get("nonce")
        if action.get("type") != "transfer" or not isinstance(amt, int) or isinstance(amt, bool) or amt <= 0 \
                or not isinstance(nonce, str) or not nonce or frm == to:
            return self._reject(400, "malformed action", "bad type/amount/nonce or from == to", action, ahash, vr.journal)
        if self.balance(frm) is None or self.balance(to) is None:
            return self._reject(400, "unknown account", "unknown account", action, ahash, vr.journal)

        # 8. nonce + money move, atomically
        try:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM transfers WHERE nonce = ?", (nonce,)).fetchone():
                self.db.execute("ROLLBACK")
                return self._reject(403, REJECT_PROOF, "nonce already used (proof replay)", action, ahash, vr.journal)
            if self.balance(frm) < amt:
                self.db.execute("ROLLBACK")
                return self._reject(400, "insufficient funds", "insufficient funds", action, ahash, vr.journal)
            self.db.execute("UPDATE accounts SET balance_pkr = balance_pkr - ? WHERE id = ?", (amt, frm))
            self.db.execute("UPDATE accounts SET balance_pkr = balance_pkr + ? WHERE id = ?", (amt, to))
            self.db.execute(
                "INSERT INTO transfers (from_acc, to_acc, amount_pkr, memo, nonce, action_ts, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (frm, to, amt, str(action.get("memo", "")), nonce, action.get("ts"), time.time()),
            )
            self.db.execute("COMMIT")
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise
        self._log(True, 200, "accepted", action, ahash, vr.journal)
        return 200, {"accepted": True, "from": frm, "to": to, "amount_pkr": amt, "nonce": nonce,
                     "balance_from": self.balance(frm), "balance_to": self.balance(to)}


def bank_from_config(cfg: Optional[dict] = None) -> Bank:
    cfg = cfg or load_config()
    db = cfg["db"] or str(HERE / "bank.db")
    return Bank(db, cfg["certified_model_hash"], cfg["certified_policy_hash"], vc_verify_verifier(cfg))


if __name__ == "__main__":
    # Print the hashes to put in config.json:
    #   python3 demo/bank/bank_core.py policy-hash guests/agent_safety/policy.json   -> "certified_policy_hash"
    #   python3 demo/bank/bank_core.py model-hash guests/agent_safety/weights.json   -> "certified_model_hash"
    if len(sys.argv) == 3 and sys.argv[1] == "policy-hash":
        with open(sys.argv[2], encoding="utf-8") as f:
            print(policy_hash(json.load(f)))
    elif len(sys.argv) == 3 and sys.argv[1] == "model-hash":
        print(canonical.safety_model_hash_file(sys.argv[2]))   # docs/contracts.md addition 10
    else:
        sys.exit("usage: bank_core.py policy-hash <policy.json> | model-hash <weights.json>")
