#!/usr/bin/env python3
"""Recorder for the LIVE STUB elasticity test. STUB / plumbing only: no proofs, nothing here is a result.

Every --interval s (default 2) it appends one row to infra/results/autoscale_live_stub.csv:

  t_s                      seconds since this recorder started
  wall_time                local clock time of the row (YYYY-MM-DD HH:MM:SS)
  public_queue             tasks waiting in Redis q:public (not yet taken by any worker)
  public_vms_target        VMs the autoscaler asked for: MIG vc-public targetSize
  public_vms_running       vc-public-* VMs GCP reports as RUNNING (booted; worker may still be starting)
  public_workers_ready     public workers with a live heartbeat (worker:<id> in Redis, last 15 s)
  conf_queue               tasks waiting in Redis q:confidential
  conf_vm_state            GCP state of vc-conf-1 (TERMINATED = stopped, PROVISIONING/STAGING = starting,
                           RUNNING, STOPPING); "none" if it doesn't exist
  conf_workers_ready       confidential workers with a live heartbeat
  total_vcpus              vCPUs held by all vc-* VMs not stopped (PROVISIONING/STAGING/RUNNING/STOPPING),
                           4 per VM; the autoscaler must keep this <= 28
  autoscaler_last_decision the latest non-tick line of the autoscaler log (scale/hold/cap/error/start/stop)

GCP columns come from a background thread that reads the Compute API every ~2 s (token from
`gcloud auth print-access-token`, kept in memory, never printed). If its last good read is older than
10 s the GCP columns are left EMPTY rather than repeated: empty = unknown, never made up.

It also logs per-task transitions of stub-* tasks to infra/results/autoscale_live_stub_tasks.csv
(queued / busy on <worker> / left_queue_unseen / not_busy) so lost tasks and the issue-8 window
(popped but not yet marked busy) can be checked afterwards.

  .venv/bin/python infra/autoscaler/record_live.py            # record (run detached; pid in infra/.run/record_live.pid)
  .venv/bin/python infra/autoscaler/record_live.py --status   # one-line live status that follows the CSV
  .venv/bin/python infra/autoscaler/record_live.py --status --once
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vc_common import INFRA, get_redis, heartbeats, load_env, vcpus_of  # noqa: E402

COLUMNS = ["t_s", "wall_time", "public_queue", "public_vms_target", "public_vms_running", "public_workers_ready",
           "conf_queue", "conf_vm_state", "conf_workers_ready", "total_vcpus", "autoscaler_last_decision"]
TASK_COLUMNS = ["t_s", "wall_time", "task_id", "pool", "event", "worker_id"]
OUT = INFRA / "results" / "autoscale_live_stub.csv"
TASKS_OUT = INFRA / "results" / "autoscale_live_stub_tasks.csv"
AS_LOG = INFRA / ".run" / "autoscaler_live.log"
PIDF = INFRA / ".run" / "record_live.pid"
HOLDS_CPU = {"PROVISIONING", "STAGING", "RUNNING", "STOPPING"}
DECISION = re.compile(r"^\d\d:\d\d:\d\d (\[dry-run\] )?(scale|hold|cap|error|start|stop)\b")
STALE_S = 10


class GcpPoller(threading.Thread):
    """Reads MIG target size + vc-* instance states via the Compute REST API."""

    def __init__(self, cfg: dict, every: float):
        super().__init__(daemon=True)
        import httpx

        self.http = httpx.Client(timeout=8)
        self.cfg, self.every = cfg, every
        self.token, self.token_at = None, 0.0
        self.snap: dict | None = None   # {"at", "target", "vms": [(name, status)]}
        self.err = ""
        self.stop = threading.Event()
        base = f"https://compute.googleapis.com/compute/v1/projects/{cfg['PROJECT_ID']}/zones/{cfg['ZONE']}"
        self.mig_url = f"{base}/instanceGroupManagers/vc-public"
        self.vms_url = f"{base}/instances"

    def _token(self) -> str:
        if not self.token or time.time() - self.token_at > 15 * 60:
            p = subprocess.run(["gcloud", "auth", "print-access-token", "--quiet"], capture_output=True, text=True)
            if p.returncode != 0:
                raise RuntimeError("gcloud auth print-access-token failed (run: gcloud auth login)")
            self.token, self.token_at = p.stdout.strip(), time.time()
        return self.token

    def _get(self, url: str, params: dict) -> tuple[int, dict]:
        r = self.http.get(url, params=params, headers={"Authorization": f"Bearer {self._token()}"})
        if r.status_code == 401:            # token expired early: refresh once
            self.token = None
            r = self.http.get(url, params=params, headers={"Authorization": f"Bearer {self._token()}"})
        return r.status_code, (r.json() if r.content else {})

    def poll(self) -> None:
        code, mig = self._get(self.mig_url, {"fields": "targetSize"})
        if code == 404:
            target = 0                      # no MIG = nothing asked for
        elif code == 200:
            target = int(mig.get("targetSize", 0))
        else:
            raise RuntimeError(f"MIG read HTTP {code}")
        code, vms = self._get(self.vms_url, {"filter": 'name eq "vc-.*"', "fields": "items(name,status)"})
        if code != 200:
            raise RuntimeError(f"instances read HTTP {code}")
        self.snap = {"at": time.time(), "target": target,
                     "vms": [(v["name"], v["status"]) for v in vms.get("items", [])]}

    def run(self) -> None:
        while not self.stop.is_set():
            t0 = time.monotonic()
            try:
                self.poll()
                self.err = ""
            except Exception as e:  # keep going; the row shows empty GCP columns once stale
                self.err = f"{type(e).__name__}: {e}"[:200]
            self.stop.wait(max(0.0, self.every - (time.monotonic() - t0)))


def last_decision(log: Path) -> str:
    if not log.exists():
        return ""
    with open(log, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - 16384))
        lines = f.read().decode(errors="replace").splitlines()
    for line in reversed(lines):
        if DECISION.match(line):
            return " ".join(line.split())
    return ""


class TaskTracker:
    """stub-* task states from queue contents + busy heartbeats. Writes one row per transition."""

    def __init__(self, path: Path, t0: float):
        self.t0 = t0
        new = not path.exists()
        self.f = open(path, "a", newline="")
        self.w = csv.writer(self.f)
        if new:
            self.f.write("# STUB / plumbing only. Per-task transitions seen by record_live.py every 2 s.\n"
                         "# queued = first seen in q:<pool>; busy = first seen in a busy heartbeat; "
                         "left_queue_unseen = gone from the queue but in no busy heartbeat yet (issue 8 window, "
                         "or lost); not_busy = was busy, now in no heartbeat (finished, or its worker died)\n")
            self.w.writerow(TASK_COLUMNS)
        self.state: dict[str, str] = {}   # task_id -> queued|unseen|busy|done
        self.pool: dict[str, str] = {}

    def update(self, now: float, queued: dict[str, str], busy: dict[str, tuple[str, str]]) -> None:
        def emit(tid, ev, wid=""):
            self.w.writerow([f"{now - self.t0:.1f}", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                             tid, self.pool.get(tid, ""), ev, wid])

        for tid, pool in queued.items():
            if tid not in self.state:
                self.state[tid], self.pool[tid] = "queued", pool
                emit(tid, "queued")
        for tid, (pool, wid) in busy.items():
            if self.state.get(tid) != "busy":
                self.pool.setdefault(tid, pool)
                self.state[tid] = "busy"
                emit(tid, "busy", wid)
        for tid, st in list(self.state.items()):
            if st == "queued" and tid not in queued and tid not in busy:
                self.state[tid] = "unseen"
                emit(tid, "left_queue_unseen")
            elif st == "busy" and tid not in busy:
                self.state[tid] = "done"
                emit(tid, "not_busy")
        self.f.flush()


def record(a) -> int:
    cfg = load_env()
    r = get_redis(cfg)
    r.ping()
    pub_vcpu, conf_vcpu = vcpus_of(cfg["PUBLIC_MACHINE"]), vcpus_of(cfg["CONF_MACHINE"])
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    PIDF.write_text(str(os.getpid()))
    t0 = time.time()
    new = not out.exists()
    f = open(out, "a", newline="")
    w = csv.writer(f)
    if new:
        f.write(f"# STUB elasticity test / PLUMBING ONLY: stub workers sleep instead of proving; NOT real proofs, "
                f"not a result.\n"
                f"# date {time.strftime('%Y-%m-%d')}, region {cfg['REGION']} (zone {cfg['ZONE']}); "
                f"public = MIG vc-public, {cfg['PUBLIC_MACHINE']} Spot ({pub_vcpu} vCPU each, max "
                f"{cfg.get('PUBLIC_MAX_WORKERS')}); confidential = vc-conf-1, {cfg['CONF_MACHINE']} AMD SEV "
                f"({conf_vcpu} vCPU); stub task sleep {cfg.get('STUB_TASK_SECONDS')} s; vCPU limit "
                f"{int(cfg.get('GLOBAL_CPU_CAP', 32)) - 4}\n"
                f"# one row every {a.interval:g} s; empty GCP cell = Compute API read failed or older than "
                f"{STALE_S} s (unknown, not zero). Columns explained in infra/autoscaler/record_live.py\n")
        w.writerow(COLUMNS)
        f.flush()
    tasks = TaskTracker(Path(a.tasks_out), t0)
    gcp = GcpPoller(cfg, a.interval)
    gcp.start()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    print(f"{time.strftime('%H:%M:%S')} recorder: STUB live test, row every {a.interval:g}s -> {out}", flush=True)
    last_err = ""
    while not stop.is_set():
        tick = time.monotonic()
        now = time.time()
        try:
            pipe = r.pipeline()
            pipe.lrange("q:public", 0, -1)
            pipe.lrange("q:confidential", 0, -1)
            qpub, qconf = pipe.execute()
            hbs = heartbeats(r)
        except Exception as e:
            print(f"{time.strftime('%H:%M:%S')} redis read failed: {e} (row skipped)", flush=True)
            stop.wait(a.interval)
            continue
        alive = {"public": 0, "confidential": 0}
        busy = {}
        for hb in hbs:
            p = hb.get("pool")
            if p in alive:
                alive[p] += 1
                if hb.get("state") == "busy" and str(hb.get("task_id", "")).startswith("stub-"):
                    busy[str(hb["task_id"])] = (p, str(hb.get("worker_id")))
        queued = {}
        for pool, items in (("public", qpub), ("confidential", qconf)):
            for raw in items:
                m = re.search(r'"task_id":\s*"(stub-[^"]+)"', raw)
                if m:
                    queued[m.group(1)] = pool
        tasks.update(now, queued, busy)

        snap = gcp.snap
        fresh = snap is not None and now - snap["at"] <= STALE_S
        if fresh:
            vms = snap["vms"]
            pub = [s for n, s in vms if n.startswith("vc-public-")]
            conf = [s for n, s in sorted(vms) if n.startswith("vc-conf-")]
            vm_cols = [snap["target"], sum(s == "RUNNING" for s in pub)]
            conf_state = "|".join(conf) if conf else "none"
            vcpus = (sum(s in HOLDS_CPU for s in pub) * pub_vcpu + sum(s in HOLDS_CPU for s in conf) * conf_vcpu)
        else:
            vm_cols, conf_state, vcpus = ["", ""], "", ""
        if gcp.err and gcp.err != last_err:
            print(f"{time.strftime('%H:%M:%S')} GCP read failed: {gcp.err}", flush=True)
        last_err = gcp.err
        w.writerow([f"{now - t0:.1f}", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)), len(qpub), *vm_cols,
                    alive["public"], len(qconf), conf_state, alive["confidential"], vcpus, last_decision(Path(a.as_log))])
        f.flush()
        stop.wait(max(0.0, a.interval - (time.monotonic() - tick)))
    gcp.stop.set()
    f.close()
    PIDF.unlink(missing_ok=True)
    print(f"{time.strftime('%H:%M:%S')} recorder stopped", flush=True)
    return 0


def status_line(row: dict) -> str:
    d = row.get("autoscaler_last_decision", "")
    return (f"t={float(row['t_s']):6.0f}s {row['wall_time'][11:]} | PUBLIC queue {row['public_queue']:>2} "
            f"target {row['public_vms_target'] or '?':>1} VMs running {row['public_vms_running'] or '?':>1} "
            f"workers {row['public_workers_ready']:>1} | CONF queue {row['conf_queue']} VM {row['conf_vm_state'] or '?'} "
            f"worker {row['conf_workers_ready']} | vCPU {row['total_vcpus'] or '?':>2}/28 | last: {d[:70]}")


def status(a) -> int:
    path = Path(a.out)
    seen = 0
    tty = sys.stdout.isatty()
    while True:
        rows = []
        if path.exists():
            with open(path) as f:
                rows = list(csv.DictReader(line for line in f if not line.startswith("#")))
        if rows and (len(rows) != seen or a.once):
            seen = len(rows)
            line = status_line(rows[-1])
            if a.once or not tty:
                print(line, flush=True)
            else:
                sys.stdout.write("\r" + line[: os.get_terminal_size().columns - 1].ljust(os.get_terminal_size().columns - 1))
                sys.stdout.flush()
        elif a.once:
            print("no rows yet")
        if a.once:
            return 0
        time.sleep(1)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--tasks-out", default=str(TASKS_OUT))
    ap.add_argument("--as-log", default=str(AS_LOG), help="autoscaler log to read decisions from")
    ap.add_argument("--status", action="store_true", help="show a live one-line status from the CSV, don't record")
    ap.add_argument("--once", action="store_true", help="with --status: print the latest row once and exit")
    a = ap.parse_args()
    return status(a) if a.status else record(a)


if __name__ == "__main__":
    sys.exit(main())
