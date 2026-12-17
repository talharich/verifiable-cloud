"""THE events adapter: the one place Part 3 writes (and reads back) events and pool samples.

Events (autoscaler decisions) go to Part 2's control plane, as docs/control-plane.md asks:
  POST {CONTROL_API}/events  {"kind": "scaling", "message": "...", "data": {pool, queue, old_size, new_size, ...}}
They land in Eisha's `event` table (control DB), where the dashboard reads them with her other events.
If the API is unreachable the event is printed and kept in a small local outbox, then re-sent
(oldest first) on the next successful post, so no decision is lost while the API restarts.

Pool samples (queue depth + workers per pool every tick, for the elasticity chart) are Part 3's own
data; Eisha's schema has no table for them, so they stay in a local SQLite (EVENTS_DB, default
infra/autoscaler/samples.sqlite).
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vc_common import REPO, load_env  # noqa: E402

LOCAL_DB = Path(os.environ.get("EVENTS_DB") or (REPO / "infra" / "autoscaler" / "samples.sqlite"))

LOCAL_SCHEMA = """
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
CREATE TABLE IF NOT EXISTS outbox (     -- events not yet accepted by the control API
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  body TEXT NOT NULL
);
"""


def local_conn() -> sqlite3.Connection:
    LOCAL_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(LOCAL_DB, timeout=5, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(LOCAL_SCHEMA)
    return con


class EventSink:
    def __init__(self):
        import httpx

        self.http = httpx.Client(timeout=5)
        self.api = load_env().get("CONTROL_API", "http://127.0.0.1:8000").rstrip("/")
        self.local = local_conn()
        self.target = f"control API {self.api}/events (kind=scaling)"

    def _post(self, body: dict) -> bool:
        try:
            return self.http.post(f"{self.api}/events", json=body).status_code == 200
        except Exception:
            return False

    def _flush(self) -> bool:
        for oid, raw in self.local.execute("SELECT id, body FROM outbox ORDER BY id").fetchall():
            if not self._post(json.loads(raw)):
                return False
            self.local.execute("DELETE FROM outbox WHERE id = ?", (oid,))
        return True

    def event(self, kind: str, pool: str | None = None, reason: str = "", queue_depth=None, old_size=None,
              new_size=None, dry_run: bool = False, source: str = "autoscaler", **details) -> None:
        """Every autoscaler decision. Eisha's kinds: placement|task|lease|job|scaling; ours are all
        'scaling', with our decision type (scale/hold/cap/error/start/stop) in data.decision."""
        body = {"kind": "scaling",
                "message": f"{pool or '-'}: {reason}" + (f" ({old_size} -> {new_size}, queue {queue_depth})"
                                                         if new_size is not None else ""),
                # ts = decision time (POST /events takes it since INTEGRATION_ISSUES #12 was fixed), so an
                # event re-sent later from the outbox keeps the time it was decided, not the re-send time.
                "ts": time.time(),
                "data": {"source": source, "decision": kind, "pool": pool, "queue": queue_depth,
                         "old_size": old_size, "new_size": new_size, "dry_run": bool(dry_run), **details}}
        if self._flush() and self._post(body):
            return
        self.local.execute("INSERT INTO outbox (body) VALUES (?)", (json.dumps(body),))
        print(f"events: control API not reachable, kept in local outbox: {body['message']}", file=sys.stderr)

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


def samples_since(ts: float) -> list[dict]:
    return read_local("SELECT * FROM pool_samples WHERE ts >= ? ORDER BY ts", (ts,))


def outbox_size() -> int:
    r = read_local("SELECT COUNT(*) AS n FROM outbox")
    return r[0]["n"] if r else 0
