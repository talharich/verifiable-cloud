#!/usr/bin/env python3
"""STUB WORKER: PLUMBING TEST ONLY. It does NOT prove anything.

It follows the shared contracts so the queues, heartbeats, autoscaler and dashboard can be tested
without the real Rust prover:
  - contract 2: BLPOP a task message from q:<pool>
  - contract 4: heartbeat SET worker:<id> every 5 s with a 15 s expiry
  - contract 3: POST /tasks/{task_id}/done after sleeping STUB_TASK_SECONDS (if the API is up; else log)

It never reads or writes blobs and never reports segments/cycles (they would be made up).
Nothing it produces is a result: never put its timings in bench/results/ or graphs.

Usage: worker.py --pool private|confidential|public [--id ID]
Env:   REDIS_URL (redis://:pw@host:6379/0), CONTROL_URL (optional), STUB_TASK_SECONDS (default 5),
       WORKER_ID (used if --id is not given)
SIGTERM/SIGINT: finish the current task, report it, delete the heartbeat, exit 0.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

import redis

WORKER_KIND = "stub"  # plumbing test only


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} [stub-worker] {msg}", flush=True)


class StubWorker:
    def __init__(self, pool: str, worker_id: str, redis_url: str, control_url: str, task_seconds: float):
        self.pool = pool
        self.id = worker_id
        self.r = redis.Redis.from_url(redis_url, decode_responses=True, socket_timeout=10, socket_connect_timeout=5)
        self.control_url = control_url.rstrip("/")
        self.task_seconds = task_seconds
        self.stop = threading.Event()
        self.state = "idle"
        self.task_id = None
        self.lock = threading.Lock()

    # contract 4
    def beat(self) -> None:
        with self.lock:
            hb = {"worker_id": self.id, "pool": self.pool, "state": self.state, "task_id": self.task_id}
        try:
            self.r.set(f"worker:{self.id}", json.dumps(hb), ex=15)
        except redis.RedisError as e:
            log(f"heartbeat failed: {e}")

    def heartbeat_loop(self) -> None:
        while not self.stop.is_set():
            self.beat()
            self.stop.wait(5)

    def set_state(self, state: str, task_id) -> None:
        with self.lock:
            self.state, self.task_id = state, task_id
        self.beat()  # publish state changes at once, not up to 5 s later

    # contract 3
    def report(self, result: dict) -> None:
        if not self.control_url:
            log(f"no CONTROL_URL: result not sent: {json.dumps(result)}")
            return
        url = f"{self.control_url}/tasks/{result['task_id']}/done"
        data = json.dumps(result).encode()
        for attempt in range(1, 4):
            try:
                req = urllib.request.Request(url, data=data, method="POST",
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    log(f"reported {result['task_id']} -> HTTP {resp.status}")
                    return
            except urllib.error.HTTPError as e:
                log(f"report {result['task_id']}: HTTP {e.code} (control API rejected it; fine for dummy tasks)")
                return
            except (urllib.error.URLError, OSError) as e:
                log(f"report {result['task_id']} attempt {attempt}/3: control API not reachable ({e})")
                time.sleep(1)
        log(f"control API down: result only logged: {json.dumps(result)}")

    def handle(self, raw: str) -> None:
        try:
            task = json.loads(raw)
            task_id = str(task["task_id"])
        except (json.JSONDecodeError, KeyError, TypeError):
            log(f"dropped a message that is not a valid task: {raw[:200]!r}")
            return
        self.set_state("busy", task_id)
        started = time.time()
        log(f"STUB task {task_id} ({task.get('kind')}, job {task.get('job_id')}): sleeping {self.task_seconds}s")
        time.sleep(self.task_seconds)  # finishes even on SIGTERM, like the real worker
        result = {
            "task_id": task_id,
            "status": "ok",
            "worker_id": self.id,
            "pool": self.pool,
            "started_at": round(started, 3),
            "ended_at": round(time.time(), 3),
            "output_key": task.get("output_key"),
            "segments": None,  # stub: never invents segment/cycle counts
            "cycles": None,
            "error": None,
        }
        self.report(result)
        self.set_state("idle", None)

    def run(self) -> int:
        hb = threading.Thread(target=self.heartbeat_loop, daemon=True)
        hb.start()
        queue = f"q:{self.pool}"
        log(f"STUB WORKER (plumbing test only) id={self.id} pool={self.pool} queue={queue} "
            f"task_seconds={self.task_seconds} control={'set' if self.control_url else 'unset'}")
        while not self.stop.is_set():
            try:
                item = self.r.blpop([queue], timeout=2)
            except redis.RedisError as e:
                log(f"redis error: {e}; retrying in 2s")
                self.stop.wait(2)
                continue
            if item:
                self.handle(item[1])
        try:
            self.r.delete(f"worker:{self.id}")
        except redis.RedisError:
            pass
        log("stopped cleanly (heartbeat removed)")
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="STUB worker, plumbing test only")
    ap.add_argument("--pool", required=True, choices=["private", "confidential", "public"])
    ap.add_argument("--id", default=None)
    a = ap.parse_args()
    worker_id = a.id or os.environ.get("WORKER_ID") or f"{a.pool}-{socket.gethostname()}-{os.getpid()}"
    if not worker_id.startswith("stub-"):
        worker_id = f"stub-{worker_id}"  # every stub id says so, e.g. on the dashboard
    w = StubWorker(
        pool=a.pool,
        worker_id=worker_id,
        redis_url=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"),
        control_url=os.environ.get("CONTROL_URL", ""),
        task_seconds=float(os.environ.get("STUB_TASK_SECONDS", "5")),
    )

    def on_signal(signum, _frame):
        log(f"got signal {signum}: finishing current task, then exiting")
        w.stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    return w.run()


if __name__ == "__main__":
    sys.exit(main())
