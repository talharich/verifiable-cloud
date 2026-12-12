"""THE events adapter: the one place Part 3 writes (and reads back) events and pool samples.

Where events go:
  1. Eisha's control-plane SQLite, if it exists and has an `events` table (CONTROL_DB env, or the
     first *.db / *.sqlite / *.sqlite3 under control/ that has one). Her schema isn't written yet,
     so we insert only the columns her table actually has (matched by common names) and put the
     full record as JSON in a details/data/payload column if there is one.
  2. Otherwise a local SQLite (EVENTS_DB env, default infra/autoscaler/events.sqlite).
     PROVISIONAL schema: the plan (section 2.1) names an append-only `events` table but no columns.

Pool samples (queue depth + workers per pool every tick, for the elasticity chart) are Part 3's
own data and always go to the local SQLite.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vc_common import REPO  # noqa: E402

LOCAL_DB = Path(os.environ.get("EVENTS_DB") or (REPO / "infra" / "autoscaler" / "events.sqlite"))

LOCAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,            -- unix seconds
  source TEXT NOT NULL,        -- 'autoscaler', ...
  kind TEXT NOT NULL,          -- 'scale' | 'hold' | 'cap' | 'error' | 'start' | 'stop'
  pool TEXT,
  job_id TEXT,
  queue_depth INTEGER,
  old_size INTEGER,
  new_size INTEGER,
  reason TEXT,
  dry_run INTEGER NOT NULL DEFAULT 0,
  details TEXT                 -- JSON
);
CREATE TABLE IF NOT EXISTS pool_samples (
  ts REAL NOT NULL,
  pool TEXT NOT NULL,
  queue_depth INTEGER,
  workers_alive INTEGER,       -- live heartbeats
  workers_busy INTEGER,
  target_size INTEGER,         -- VMs asked for (MIG target / running confidential VMs / private containers)
  dry_run INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS pool_samples_ts ON pool_samples(ts);
"""

# candidate column names in a foreign events table -> our field
_COLMAP = {
    "ts": "ts", "time": "ts", "timestamp": "ts", "created_at": "ts", "at": "ts",
    "source": "source", "component": "source", "actor": "source",
    "kind": "kind", "type": "kind", "event": "kind", "event_type": "kind",
    "pool": "pool", "job_id": "job_id",
    "queue_depth": "queue_depth", "old_size": "old_size", "new_size": "new_size",
    "reason": "reason", "message": "reason", "msg": "reason", "text": "reason",
    "details": "details", "detail": "details", "data": "details", "payload": "details", "meta": "details",
}


def find_control_db() -> Path | None:
    env = os.environ.get("CONTROL_DB")
    cands = [Path(env)] if env else []
    ctl = REPO / "control"
    if ctl.is_dir():
        for pat in ("*.db", "*.sqlite", "*.sqlite3"):
            cands += sorted(ctl.rglob(pat))
    for p in cands:
        if not p.is_file():
            continue
        try:
            con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2)
            ok = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone()
            con.close()
            if ok:
                return p
        except sqlite3.Error:
            continue
    return None


def local_conn() -> sqlite3.Connection:
    LOCAL_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(LOCAL_DB, timeout=5, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(LOCAL_SCHEMA)
    return con


class EventSink:
    def __init__(self):
        self.local = local_conn()
        self.control_db = find_control_db()
        self.target = f"control DB {self.control_db}" if self.control_db else f"local {LOCAL_DB}"

    def _write_control(self, rec: dict) -> bool:
        try:
            con = sqlite3.connect(self.control_db, timeout=5, isolation_level=None)
            cols = [r[1] for r in con.execute("PRAGMA table_info(events)")]
            row = {}
            for c in cols:
                f = _COLMAP.get(c.lower())
                if f is None or f not in rec:
                    continue
                v = rec[f]
                if f == "ts" and c.lower() in ("created_at", "timestamp"):
                    v = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(rec["ts"]))
                row[c] = json.dumps(rec) if f == "details" else v
            if not row:
                return False
            con.execute(f"INSERT INTO events ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
            con.close()
            return True
        except sqlite3.Error as e:
            print(f"events: control DB write failed ({e}); using local DB", file=sys.stderr)
            return False

    def event(self, kind: str, pool: str | None = None, reason: str = "", queue_depth=None, old_size=None,
              new_size=None, job_id=None, dry_run: bool = False, source: str = "autoscaler", **details) -> None:
        rec = {"ts": time.time(), "source": source, "kind": kind, "pool": pool, "job_id": job_id,
               "queue_depth": queue_depth, "old_size": old_size, "new_size": new_size,
               "reason": reason, "dry_run": int(dry_run), "details": json.dumps(details) if details else None}
        if self.control_db and self._write_control(rec):
            return
        self.local.execute(
            "INSERT INTO events (ts,source,kind,pool,job_id,queue_depth,old_size,new_size,reason,dry_run,details)"
            " VALUES (:ts,:source,:kind,:pool,:job_id,:queue_depth,:old_size,:new_size,:reason,:dry_run,:details)", rec)

    def sample(self, pool: str, queue_depth: int, alive: int, busy: int, target: int | None, dry_run: bool) -> None:
        self.local.execute("INSERT INTO pool_samples VALUES (?,?,?,?,?,?,?)",
                           (time.time(), pool, queue_depth, alive, busy, target, int(dry_run)))


# ------------------------------------------------------------------ readers (dashboard)

def read_local(sql: str, args: tuple = ()) -> list[dict]:
    if not LOCAL_DB.exists():
        return []
    con = sqlite3.connect(f"file:{LOCAL_DB}?mode=ro", uri=True, timeout=2)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    except sqlite3.Error:
        return []
    finally:
        con.close()


def recent_scaling_events(limit: int = 100) -> list[dict]:
    """Autoscaler decisions from wherever they are written (control DB or local)."""
    ctl = find_control_db()
    if ctl:
        con = sqlite3.connect(f"file:{ctl}?mode=ro", uri=True, timeout=2)
        con.row_factory = sqlite3.Row
        try:
            cols = [r[1] for r in con.execute("PRAGMA table_info(events)")]
            src = next((c for c in cols if _COLMAP.get(c.lower()) == "source"), None)
            order = "rowid"
            where = f"WHERE {src} = 'autoscaler'" if src else ""
            rows = [dict(r) for r in con.execute(f"SELECT * FROM events {where} ORDER BY {order} DESC LIMIT ?", (limit,))]
            if rows:
                return rows
        except sqlite3.Error:
            pass
        finally:
            con.close()
    return read_local("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))


def samples_since(ts: float) -> list[dict]:
    return read_local("SELECT * FROM pool_samples WHERE ts >= ? ORDER BY ts", (ts,))
