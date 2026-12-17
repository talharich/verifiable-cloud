"""Every read the dashboard makes goes through this file.

Each function returns Source(ok, data, waiting) where `waiting` is a plain sentence naming whose
component is missing. The dashboard never makes up rows: if a source doesn't exist, it says so.

Sources:
  Redis (Part 3 compose)        queue depth per pool, live worker heartbeats
  control-plane SQLite (Part 2) tables job, task, event (placement + scaling events), costs
                                CONTROL_DB, else infra/.run/control-data/vc.db, else control/vc.db
  infra samples SQLite (Part 3) per-pool queue/worker samples for the elasticity chart
  DemoBank SQLite (Part 1)      transfer decisions; BANK_DB or demo/bank/bank.db
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "infra"))
sys.path.insert(0, str(REPO / "infra" / "autoscaler"))
import events as infra_events  # noqa: E402
from vc_common import POOLS, get_redis, heartbeats, load_env, queue_depths  # noqa: E402

CFG = load_env()
WAIT_EISHA = "waiting for Eisha's component (control plane SQLite: start the control-api service)"
WAIT_BANK = "waiting for Part 1's DemoBank (no demo/bank/bank.db yet: start the bank once)"
WAIT_REDIS = "waiting for Redis (Part 3 compose: cd infra && docker compose up -d)"
WAIT_AUTOSCALER = "waiting for the autoscaler (Part 3: infra/autoscaler/autoscaler.py, --dry-run is fine)"


@dataclass
class Source:
    ok: bool
    data: Any = None
    waiting: str = ""
    extra: dict = field(default_factory=dict)


# ------------------------------------------------------------------ Redis

_redis = None


def _r():
    global _redis
    if _redis is None:
        _redis = get_redis(CFG, timeout=1.5)
    return _redis


def live_state() -> Source:
    """{'queues': {pool: depth}, 'workers': [heartbeat, ...]}"""
    try:
        return Source(True, {"queues": queue_depths(_r()), "workers": heartbeats(_r()), "ts": time.time()})
    except Exception as e:
        return Source(False, waiting=f"{WAIT_REDIS} [{type(e).__name__}]")


# ------------------------------------------------------------------ SQLite helpers

def _tables(p: Path) -> set[str]:
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2)
        try:
            return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            con.close()
    except sqlite3.Error:
        return set()


def _query(p: Path, sql: str, args: tuple = ()) -> list[dict]:
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def control_db() -> Path | None:
    """Eisha's SQLite (tables job, task, worker, event; control/db.py). CONTROL_DB, else the compose
    location infra/.run/control-data/vc.db, else control/vc.db (her native run)."""
    cands = [Path(CFG["CONTROL_DB"])] if CFG.get("CONTROL_DB") else []
    cands += [REPO / "infra" / ".run" / "control-data" / "vc.db", REPO / "control" / "vc.db"]
    for p in cands:
        if p.is_file() and {"job", "task", "event"} <= _tables(p):
            return p
    return None


# ------------------------------------------------------------------ Part 2 data (Eisha's schema)

JOBS_SQL = """
SELECT j.id AS job, j.program, j.sensitivity, j.pool,
       COALESCE(SUM(t.kind = 'prove' AND t.status = 'done'), 0) || '/' ||
         COALESCE(CAST(j.n_segments AS TEXT), '?') AS "segments proven/total",
       j.status,
       CASE WHEN j.finished_at IS NOT NULL THEN ROUND(j.finished_at - j.created_at, 1) END AS "proof time (s)",
       ROUND(COALESCE(SUM(t.cost_usd), 0), 6) AS "cost (USD)",
       j.created_at, j.error
FROM job j LEFT JOIN task t ON t.job_id = j.id
GROUP BY j.id ORDER BY j.created_at DESC LIMIT ?
"""


def jobs(limit: int = 200) -> Source:
    db = control_db()
    if not db:
        return Source(False, waiting=WAIT_EISHA)
    try:
        return Source(True, _query(db, JOBS_SQL, (limit,)), extra={"db": str(db)})
    except sqlite3.Error as e:
        return Source(False, waiting=f"{WAIT_EISHA} [read error: {e}]")


def _events(kind: str, limit: int) -> list[dict]:
    db = control_db()
    if not db:
        return []
    return _query(db, "SELECT ts, kind, job_id, message, data FROM event WHERE kind = ? ORDER BY id DESC LIMIT ?",
                  (kind, limit))


def placement_log(limit: int = 100) -> Source:
    if not control_db():
        return Source(False, waiting=WAIT_EISHA)
    rows = _events("placement", limit)
    return Source(True, rows) if rows else Source(False, waiting="no jobs placed yet (Eisha's scheduler logs each placement)")


def session_cost(since_ts: float) -> Source:
    """Sum of Eisha's per-task metering (task.cost_usd) for jobs submitted since the dashboard started."""
    db = control_db()
    if not db:
        return Source(False, waiting="waiting for Eisha's metering (control plane SQLite)")
    try:
        v = _query(db, "SELECT COALESCE(SUM(t.cost_usd), 0) AS c, COUNT(DISTINCT j.id) AS n FROM job j "
                       "LEFT JOIN task t ON t.job_id = j.id WHERE j.created_at >= ?", (since_ts,))
        return Source(True, v[0], extra={"scope": "since dashboard start"})
    except sqlite3.Error as e:
        return Source(False, waiting=f"cost read failed: {e}")


def done_job_ids(limit: int = 100) -> list[str]:
    db = control_db()
    if not db:
        return []
    return [r["id"] for r in _query(db, "SELECT id FROM job WHERE status = 'done' ORDER BY created_at DESC LIMIT ?", (limit,))]


# ------------------------------------------------------------------ Part 3 data

def scaling_events(limit: int = 100) -> Source:
    """Autoscaler decisions, posted to Eisha's API as kind=scaling (infra/autoscaler/events.py)."""
    if not control_db():
        return Source(False, waiting=WAIT_EISHA)
    rows = _events("scaling", limit)
    for r in rows:
        try:
            r.update({k: v for k, v in json.loads(r.pop("data") or "{}").items() if k != "source"})
        except json.JSONDecodeError:
            pass
        if r.get("decided_at"):  # only events stored before 2026-12-13 (#12 fix): their ts was the receive time
            r["received_ts"], r["ts"] = r.get("ts"), r.pop("decided_at")
    n = infra_events.outbox_size()
    extra = {"outbox": n}
    return Source(True, rows, extra=extra) if rows else Source(False, waiting=WAIT_AUTOSCALER, extra=extra)


def pool_samples(window_s: float) -> Source:
    rows = infra_events.samples_since(time.time() - window_s)
    return Source(True, rows) if rows else Source(False, waiting=WAIT_AUTOSCALER)


def worker_dev_mode() -> Source:
    """Are the compose private workers in dev mode (FAKE proofs)? Read from the running containers,
    because neither the job table nor the task result records it."""
    import subprocess

    try:
        ids = subprocess.run(["docker", "ps", "-q", "--filter", "label=com.docker.compose.service=worker"],
                             capture_output=True, text=True, timeout=5).stdout.split()
        if not ids:
            return Source(False, waiting="no compose worker containers running")
        out = subprocess.run(["docker", "inspect", "--format", "{{range .Config.Env}}{{println .}}{{end}}", *ids],
                             capture_output=True, text=True, timeout=5).stdout
        vals = {l.split("=", 1)[1].strip().lower() for l in out.splitlines() if l.startswith("RISC0_DEV_MODE=")}
        dev = bool(vals & {"1", "true", "yes"})
        return Source(True, dev, extra={"mixed": len(vals) > 1})
    except Exception as e:
        return Source(False, waiting=f"can't read worker settings ({type(e).__name__})")


# ------------------------------------------------------------------ Part 1 data

def bank_db() -> Path | None:
    p = Path(CFG["BANK_DB"]) if CFG.get("BANK_DB") else REPO / "demo" / "bank" / "bank.db"
    return p if p.is_file() and "decisions" in _tables(p) else None


def bank_decisions(limit: int = 50) -> Source:
    db = bank_db()
    if not db:
        return Source(False, waiting=WAIT_BANK)
    try:
        rows = _query(db, "SELECT at, accepted, http_status, reason, from_acc, to_acc, amount_pkr, nonce, action_hash "
                          "FROM decisions ORDER BY id DESC LIMIT ?", (limit,))
        return Source(True, rows) if rows else Source(False, waiting="DemoBank is up but has no transfer requests yet")
    except sqlite3.Error as e:
        return Source(False, waiting=f"{WAIT_BANK} [read error: {e}]")


# ------------------------------------------------------------------ verifier page

VC_DIR = REPO / "infra" / ".run" / "vc"   # vc-verify + programs.json copied out of the worker image


def programs_json() -> Path:
    """The programs.json the worker image was built with (its image IDs), else Part 1's committed one.
    They differ while guests' Cargo.lock files aren't committed (infra/INTEGRATION_ISSUES.md)."""
    if os.environ.get("PROGRAMS_JSON"):
        return Path(os.environ["PROGRAMS_JSON"])
    if (VC_DIR / "programs.json").is_file():
        return VC_DIR / "programs.json"
    return REPO / "guests" / "programs.json"


def programs() -> list[str]:
    try:
        return [e["name"] for e in json.loads(programs_json().read_text())]
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        return []


def vc_verify_path() -> Path | None:
    import shutil

    for c in (CFG.get("VC_VERIFY"), VC_DIR / "vc-verify", REPO / "worker" / "target" / "release" / "vc-verify",
              shutil.which("vc-verify")):
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return Path(c)
    return None


def fetch_receipt(job_id: str) -> Source:
    """GET {CONTROL_API}/jobs/{id}/receipt (plan 2.1). Returns raw receipt bytes."""
    import httpx

    api = CFG.get("CONTROL_API", "http://127.0.0.1:8000").rstrip("/")
    try:
        resp = httpx.get(f"{api}/jobs/{job_id}/receipt", timeout=10)
    except httpx.HTTPError as e:
        return Source(False, waiting=f"control API not reachable at {api} (Eisha's component) [{type(e).__name__}]")
    if resp.status_code == 409:
        return Source(False, waiting=f"job {job_id} is not finished yet")
    if resp.status_code != 200:
        return Source(False, waiting=f"control API answered HTTP {resp.status_code} for job {job_id}")
    import base64

    return Source(True, base64.b64decode(resp.json()["receipt_b64"]))
