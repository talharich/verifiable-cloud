"""Get a proof for agent_safety_check, behind one interface with two backends.

    prover = make_prover("control-api" | "local")
    res = prover.prove(guest_input: bytes, on_tick=None) -> ProofResult

control-api  (default) POST /jobs to the real control plane (sensitivity high -> private pool), poll GET /jobs/{id},
             then GET /jobs/{id}/receipt. The proof is made by the shared worker image (infra/demo_up.sh real:
             vc-worker:d6dbc79b2fb0), so receipts are checked with that image's vc-verify (infra/.run/vc/) and the
             committed guests/programs.json (= the image's IDs, issue 20).
local        (--local) The old laptop-only path of worker/tests/e2e.sh: tasks pushed to Redis q:private, one locally
             built vc-worker (start_local.sh) runs them, results arrive at worker/tests/mock_control.py, blobs go
             through vc-blob. Uses the local build's IDs (guests/programs.local.json if present). Input and
             segments are AES-256-GCM encrypted with a per-job key. Keys are <pool>/jobs/<job_id>/... (addition 12).
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
RUN_DIR = Path(os.environ.get("AGENT_RUN_DIR", HERE / ".run"))
BIN = REPO / "worker" / "target" / "release"                 # local build (--local)
IMAGE_VC = REPO / "infra" / ".run" / "vc"                       # vc-verify copied out of the worker image
PROGRAM = "agent_safety_check"


@dataclass
class ProofResult:
    ok: bool
    receipt: bytes = b""
    error: str = ""              # guest / worker error text when ok is False
    why: str = ""                # "policy", "classifier" or "other" when the guest rejected the action
    seconds: float = 0.0         # proving wall time (first task pushed -> receipt in hand)
    chunks: Optional[int] = None
    dev_mode: Optional[bool] = None
    steps: list = field(default_factory=list)   # (kind, seconds) per task, as the worker reported
    job_id: str = ""             # control plane job id (control-api backend)


def classify_rejection(err: str) -> str:
    """The guest panics with 'REJECT: ...' (guests/agent_safety/methods/guest/src/main.rs)."""
    if "prompt injection" in err:
        return "classifier"
    if "REJECT:" in err:
        return "policy"
    return "other"


def reject_reason(err: str) -> str:
    """The guest's own words, e.g. 'recipient is not on the policy allow-list'."""
    if "REJECT:" in err:
        return err.split("REJECT:", 1)[1].split("\n")[0].strip().rstrip("'\"").strip()
    return err.strip().splitlines()[0][:200] if err.strip() else "unknown error"


LOCAL = False                    # set by make_prover("local"): the old laptop-only path


def programs_json() -> Path:
    """PROGRAMS_JSON if set. Default: the committed guests/programs.json (the shared image's IDs). Only with --local:
    the local build's guests/programs.local.json if present (same rule as start_local.sh)."""
    env = os.environ.get("PROGRAMS_JSON")
    if env:
        return Path(env)
    local = REPO / "guests" / "programs.local.json"
    return local if LOCAL and local.exists() else REPO / "guests" / "programs.json"


def vc_verify_bin() -> Path:
    """--local: the local build's vc-verify. Default: the one from the worker image (infra/extract_verifier.sh)."""
    return BIN / "vc-verify" if LOCAL or not (IMAGE_VC / "vc-verify").exists() else IMAGE_VC / "vc-verify"


def vc_verify(receipt: bytes, dev: bool = False) -> tuple[bool, str]:
    """vc-verify on the agent's side, so the screen shows VALID/INVALID before the bank decides. dev=True accepts
    FAKE dev-mode receipts, exactly like the bank started by start_local.sh dev."""
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    p = RUN_DIR / "verify.receipt"
    p.write_bytes(receipt)
    out = subprocess.run([str(vc_verify_bin()), str(p), "--program", PROGRAM, "--programs", str(programs_json()), "--json"],
                         capture_output=True, text=True,
                         env={**os.environ, "RISC0_DEV_MODE": "1"} if dev else {k: v for k, v in os.environ.items() if k != "RISC0_DEV_MODE"})
    try:
        j = json.loads(out.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return False, out.stderr.strip()[:200]
    return bool(j.get("valid")) and out.returncode == 0, str(j.get("receipt_kind") or j.get("error") or "")


class LocalProver:
    name = "local"

    def __init__(self, run_dir: Path = RUN_DIR, pool: str = "private"):
        self.run_dir, self.pool = run_dir, pool
        self.mock_log = run_dir / "mock_results.jsonl"
        self.env = {**os.environ, "BLOB_BACKEND": "local", "BLOB_DIR": str(run_dir / "blobs")}
        if not (run_dir / "mode").exists():
            raise RuntimeError(f"local pieces are not running: start them with demo/agent/start_local.sh dev|real")
        self.mode = (run_dir / "mode").read_text().strip()

    def _redis(self, *args: str) -> str:
        return subprocess.run(["redis-cli", *args], capture_output=True, text=True, check=True).stdout.strip()

    def _blob(self, op: str, key: str, path: Path) -> None:
        subprocess.run([str(BIN / "vc-blob"), op, key, str(path)], env=self.env, check=True, capture_output=True)

    def _push(self, kind: str, fields: dict) -> str:
        self.n += 1
        tid = f"t_{self.job}_{self.n}"
        msg = {"task_id": tid, "job_id": self.job, "kind": kind, "pool": self.pool, "program": PROGRAM, **fields}
        self._redis("RPUSH", f"q:{self.pool}", json.dumps(msg))
        return tid

    def _wait(self, tid: str, on_tick) -> dict:
        while True:
            if self.mock_log.exists():
                for line in self.mock_log.read_text().splitlines():
                    r = json.loads(line)
                    if r.get("task_id") == tid:
                        return r
            if on_tick:
                on_tick()
            time.sleep(0.2)

    def prove(self, guest_input: bytes, on_tick: Optional[Callable[[], None]] = None) -> ProofResult:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.job, self.n = f"j_agent_{stamp}", 0
        k = f"{self.pool}/jobs/{self.job}"
        work = self.run_dir / "jobs" / self.job
        work.mkdir(parents=True, exist_ok=True)
        key = base64.b64encode(os.urandom(32)).decode()
        (work / "in.bin").write_bytes(guest_input)
        subprocess.run([str(BIN / "vc-crypt"), "enc", key, str(work / "in.bin"), str(work / "in.enc")], check=True, capture_output=True)
        t0 = time.time()
        self._blob("put", f"{k}/input.bin", work / "in.enc")
        res = ProofResult(ok=False, dev_mode=None)

        def done(r: dict, kind: str) -> bool:
            res.steps.append((kind, r["ended_at"] - r["started_at"]))
            res.dev_mode = r.get("dev_mode", res.dev_mode)
            if r["status"] != "ok":
                res.error = r.get("error") or "task failed"
                res.why = classify_rejection(res.error)
                res.seconds = time.time() - t0
                return False
            return True

        r = self._wait(self._push("execute", {"input_key": f"{k}/input.bin", "output_key": f"{k}/journal.bin", "enc_key_b64": key}), on_tick)
        if not done(r, "execute"):
            return res
        res.chunks = n = r["segments"]
        tids = [self._push("prove", {"segment_key": f"{k}/seg/{i}.bin", "output_key": f"{k}/rcpt/{i}.bin", "enc_key_b64": key}) for i in range(n)]
        for t in tids:
            if not done(self._wait(t, on_tick), "prove"):
                return res
        rk = lambda a, b: f"{k}/rcpt/{a}.bin" if a == b else f"{k}/rcpt/{a}-{b}.bin"
        level = [(i, i) for i in range(n)]
        while len(level) > 1:                      # binary tree, left = earlier chunks (worker/README.md)
            nxt, tids = [], []
            for i in range(0, len(level), 2):
                if i + 1 < len(level):
                    (a, b), (c, d) = level[i], level[i + 1]
                    tids.append(self._push("join", {"left_key": rk(a, b), "right_key": rk(c, d), "output_key": rk(a, d)}))
                    nxt.append((a, d))
                else:
                    nxt.append(level[i])
            for t in tids:
                if not done(self._wait(t, on_tick), "join"):
                    return res
            level = nxt
        a, b = level[0]
        if not done(self._wait(self._push("finalize", {"input_key": rk(a, b), "output_key": f"{k}/receipt.bin"}), on_tick), "finalize"):
            return res
        self._blob("get", f"{k}/receipt.bin", work / "receipt.bin")
        res.ok, res.receipt, res.seconds = True, (work / "receipt.bin").read_bytes(), time.time() - t0
        return res


class ControlApiProver:
    """The real control plane (module docstring). Direct to the laptop's API (no tunnel, no token needed)."""
    name = "control-api"

    def __init__(self, url: Optional[str] = None):
        self.url = (url or os.environ.get("CONTROL_URL", "http://127.0.0.1:8000")).rstrip("/")
        self.mode = "unknown"

    def _call(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def prove(self, guest_input: bytes, on_tick: Optional[Callable[[], None]] = None) -> ProofResult:
        t0 = time.time()
        job = self._call("POST", "/jobs", {"program": PROGRAM, "input_b64": base64.b64encode(guest_input).decode(),
                                           "sensitivity": "high"})
        jid = job["job_id"]
        self.last_job = jid
        while True:
            st = self._call("GET", f"/jobs/{jid}")
            if st["status"] in ("done", "failed", "cancelled"):
                break
            for _ in range(5):
                if on_tick:
                    on_tick()
                time.sleep(0.2)
        dm = st.get("dev_mode")
        res = ProofResult(ok=False, seconds=time.time() - t0, chunks=st.get("n_segments"),
                          dev_mode=None if dm is None else bool(dm), job_id=jid)
        if st["status"] != "done":
            res.error = st.get("error") or f"job {st['status']}"
            res.why = classify_rejection(res.error)
            return res
        res.receipt = base64.b64decode(self._call("GET", f"/jobs/{jid}/receipt")["receipt_b64"])
        res.ok, res.seconds = True, time.time() - t0
        return res


def make_prover(backend: str):
    global LOCAL
    LOCAL = backend == "local"
    return LocalProver() if LOCAL else ControlApiProver()
