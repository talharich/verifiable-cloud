"""Every read the dashboard makes goes through this file.

Each function returns Source(ok, data, waiting) where `waiting` is a plain sentence naming whose
component is missing. The dashboard never makes up rows: if a source doesn't exist, it says so.

Sources:
  Redis (Part 3 compose)        queue depth per pool, live worker heartbeats
  control-plane SQLite (Part 2) jobs, tasks, placement events, costs; CONTROL_DB or control/**/*.db
  infra events SQLite (Part 3)  autoscaler decisions + pool samples (infra/autoscaler/events.py)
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
WAIT_EISHA = "waiting for Eisha's component (control plane SQLite in control/)"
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

def _find_db(table: str, env_key: str, folder: Path) -> Path | None:
    cands = [Path(CFG[env_key])] if CFG.get(env_key) else []
    if folder.is_dir():
        for pat in ("*.db", "*.sqlite", "*.sqlite3"):
            cands += sorted(folder.rglob(pat))
    for p in cands:
        if p.is_file() and table in _tables(p):
            return p
    return None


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
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def _cols(p: Path, table: str) -> list[str]:
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2)
    try:
        return [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
    finally:
        con.close()


def _pick(cols: list[str], *names: str) -> str | None:
    low = {c.lower(): c for c in cols}
    return next((low[n] for n in names if n in low), None)


def control_db() -> Path | None:
    return _find_db("jobs", "CONTROL_DB", REPO / "control")


# ------------------------------------------------------------------ Part 2 data

def jobs(limit: int = 200) -> Source:
    """Jobs table as Eisha's schema has it, plus segments proven/total from `tasks` if present."""
    db = control_db()
    if not db:
        return Source(False, waiting=WAIT_EISHA)
    try:
        cols = _cols(db, "jobs")
        order = _pick(cols, "created_at", "submitted_at", "ts", "id") or "rowid"
        rows = _query(db, f"SELECT * FROM jobs ORDER BY {order} DESC LIMIT ?", (limit,))
        if "tasks" in _tables(db):
            tcols = _cols(db, "tasks")
            jid, kind, status = _pick(tcols, "job_id"), _pick(tcols, "kind"), _pick(tcols, "status")
            if jid and kind and status:
                seg = {r["j"]: (r["done"], r["total"]) for r in _query(
                    db, f"SELECT {jid} AS j, SUM({status} IN ('ok','done')) AS done, COUNT(*) AS total "
                        f"FROM tasks WHERE {kind}='prove' GROUP BY {jid}")}
                key = _pick(cols, "id", "job_id")
                for r in rows:
                    d = seg.get(r.get(key)) if key else None
                    r["segments proven/total"] = f"{d[0]}/{d[1]}" if d else ""
        return Source(True, rows, extra={"db": str(db)})
    except sqlite3.Error as e:
        return Source(False, waiting=f"{WAIT_EISHA} [read error: {e}]")


def placement_log(limit: int = 100) -> Source:
    db = _find_db("events", "CONTROL_DB", REPO / "control")
    if not db:
        return Source(False, waiting=WAIT_EISHA)
    try:
        cols = _cols(db, "events")
        kind = _pick(cols, "kind", "type", "event", "event_type")
        where = f"WHERE {kind} LIKE '%place%'" if kind else ""
        rows = _query(db, f"SELECT * FROM events {where} ORDER BY rowid DESC LIMIT ?", (limit,))
        return Source(True, rows) if rows else Source(False, waiting="no placement events yet (Eisha's scheduler logs them)")
    except sqlite3.Error as e:
        return Source(False, waiting=f"{WAIT_EISHA} [read error: {e}]")


def session_cost(since_ts: float) -> Source:
    """Sum of per-job cost from Eisha's metering for jobs since the dashboard session started."""
    db = control_db()
    if not db:
        return Source(False, waiting="waiting for Eisha's metering (job costs in the control plane SQLite)")
    cols = _cols(db, "jobs")
    cost = _pick(cols, "cost_usd", "cost", "total_cost")
    if not cost:
        return Source(False, waiting="waiting for Eisha's metering (jobs table has no cost column yet)")
    ts = _pick(cols, "created_at", "submitted_at", "ts")
    try:
        if ts:
            v = _query(db, f"SELECT COALESCE(SUM({cost}),0) AS c, COUNT(*) AS n FROM jobs "
                           f"WHERE CAST(strftime('%s', {ts}) AS REAL) >= ? OR {ts} >= ?", (since_ts, since_ts))
        else:
            v = _query(db, f"SELECT COALESCE(SUM({cost}),0) AS c, COUNT(*) AS n FROM jobs")
        return Source(True, v[0], extra={"scope": "since dashboard start" if ts else "all jobs (no timestamp column)"})
    except sqlite3.Error as e:
        return Source(False, waiting=f"cost read failed: {e}")


def done_job_ids(limit: int = 100) -> list[str]:
    db = control_db()
    if not db:
        return []
    cols = _cols(db, "jobs")
    key, status = _pick(cols, "id", "job_id"), _pick(cols, "status")
    if not key:
        return []
    where = f"WHERE {status} IN ('done','ok','finished')" if status else ""
    return [str(r["k"]) for r in _query(db, f"SELECT {key} AS k FROM jobs {where} ORDER BY rowid DESC LIMIT ?", (limit,))]


# ------------------------------------------------------------------ Part 3 data

def scaling_events(limit: int = 100) -> Source:
    rows = infra_events.recent_scaling_events(limit)
    return Source(True, rows) if rows else Source(False, waiting=WAIT_AUTOSCALER)


def pool_samples(window_s: float) -> Source:
    rows = infra_events.samples_since(time.time() - window_s)
    return Source(True, rows) if rows else Source(False, waiting=WAIT_AUTOSCALER)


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

def programs() -> list[str]:
    p = Path(os.environ.get("PROGRAMS_JSON") or REPO / "guests" / "programs.json")
    try:
        return [e["name"] for e in json.loads(p.read_text())]
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        return []


def programs_json() -> Path:
    return Path(os.environ.get("PROGRAMS_JSON") or REPO / "guests" / "programs.json")


def vc_verify_path() -> Path | None:
    import shutil

    for c in (CFG.get("VC_VERIFY"), REPO / "worker" / "target" / "release" / "vc-verify", shutil.which("vc-verify")):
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
    if resp.status_code != 200:
        return Source(False, waiting=f"control API answered HTTP {resp.status_code} for job {job_id}")
    return Source(True, resp.content)
