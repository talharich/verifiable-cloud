#!/usr/bin/env python3
"""E4 Elasticity: a burst of 20 jobs, then silence. 3 runs.

  .venv/bin/python bench/e4_burst.py [--jobs 20] [--runs 3] [--loops 200] [--po2 19]

Each run starts with vc-public at 0 VMs, submits the burst (hash_loop, sensitivity low), and then
samples every 2 s: queue depth per pool, live/busy public workers, VMs requested (MIG target size)
and jobs finished, until every job is done AND the pool is back to 0 VMs (or --timeout).
The LIVE autoscaler must be running (infra/up.sh): this measures what it does.
The scheduler is set to all_public for the run (hybrid would upgrade a 20-job public queue to idle
private workers) and back to hybrid at the end. A run is written only if every finished job's
receipt verifies with vc-verify (dev mode off), so dev-mode (fake) runs never become results.

Output (raw rows; graphs come from bench/plot.py):
  bench/results/e4_burst_samples.csv  one row per 2 s sample
  bench/results/e4_burst_summary.csv  per run: seconds to first public worker (cold start),
                                      to all jobs done, and back to zero VMs
"""
from __future__ import annotations

import argparse
import sys
import threading
import time

import httpx

from bench_common import (CFG, RESULTS, Status, append_rows, autoscaler_running, get_redis, hashloop_input, heartbeats,
                          mig_target, now_iso, queue_depths_safe, refuse_stub, require_api, set_mode, status_of, submit, verify_receipt,
                          DONE, FAILED, job)

SAMPLE_COLS = ["date", "region", "machine_type", "worker_kind", "run", "t_s", "q_public", "q_confidential", "q_private",
               "workers_public", "busy_public", "vms_requested_public", "jobs_done", "jobs_total"]
SUMMARY_COLS = ["date", "region", "machine_type", "worker_kind", "run", "jobs", "loops", "segment_po2",
                "first_public_worker_s", "all_done_s", "back_to_zero_s", "jobs_failed", "receipts_valid"]


class MigWatcher(threading.Thread):
    """gcloud is slow (~1-2 s), so the MIG target size is read in the background every 5 s."""

    def __init__(self):
        super().__init__(daemon=True)
        self.value = None
        self.stop = False

    def run(self):
        while not self.stop:
            v = mig_target()
            if v is not None:
                self.value = v
            time.sleep(5)


def wait_zero(timeout=900) -> None:
    st = Status(timeout, "waiting for vc-public at 0 VMs before the run: ")
    while st.elapsed() < timeout:
        t = mig_target()
        pub = [h for h in heartbeats(get_redis(CFG)) if h.get("pool") == "public"]
        if t == 0 and not pub:
            st.done("vc-public is at 0")
            return
        st.update(f"target {t}, {len(pub)} public workers alive")
        time.sleep(5)
    sys.exit("STOP: vc-public did not reach 0 (is the autoscaler running live?)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=20)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--loops", type=int, default=200, help="hash_loop loops per job (200 = 2 segments at po2 19)")
    ap.add_argument("--po2", type=int, default=19)
    ap.add_argument("--timeout", type=float, default=3 * 3600)
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()

    http = httpx.Client()
    require_api(http)
    if not autoscaler_running():
        sys.exit("STOP: the live autoscaler isn't running (infra/up.sh starts it). E4 measures what it does.")
    if "stub" in CFG.get("WORKER_IMAGE", ""):
        sys.exit("STOP: WORKER_IMAGE is the stub. Benchmarks only record real workers.")
    print(f"E4: {a.runs} runs of a {a.jobs}-job burst; the autoscaler may run up to {CFG['PUBLIC_MAX_WORKERS']} Spot VMs "
          f"(about ${int(CFG['PUBLIC_MAX_WORKERS']) * float(CFG.get('EST_PUBLIC_USD_PER_HOUR') or 0.08):.2f}/hour at peak, estimate).")
    if not a.yes and input("Go? [y/N] ").strip().lower() not in ("y", "yes"):
        return 1

    r = get_redis(CFG)
    set_mode(http, "all_public")
    mig = MigWatcher()
    mig.start()
    for run in range(1, a.runs + 1):
        wait_zero()
        t0 = time.time()
        jids = [submit(http, "hash_loop", hashloop_input(a.loops), "low", a.po2) for _ in range(a.jobs)]
        print(f"run {run}/{a.runs}: {len(jids)} jobs submitted in {time.time() - t0:.1f} s")
        finished: dict[str, str] = {}
        first_worker = all_done = back_zero = None
        rows = []
        st = Status(a.timeout, f"run {run}: ")
        kind = ""
        while st.elapsed() < a.timeout:
            t = round(time.time() - t0, 1)
            for jid in jids:
                if jid not in finished:
                    try:
                        s = status_of(job(http, jid))
                    except Exception:
                        continue
                    if s in DONE | FAILED:
                        finished[jid] = s
            q = queue_depths_safe(r)
            pub = [h for h in heartbeats(r) if h.get("pool") == "public"]
            if pub:
                kind = "stub" if any(str(h["worker_id"]).startswith("stub-") for h in pub) else "real"
                if kind == "stub":
                    sys.exit("STOP: a stub worker joined the public pool; results would be fake. Nothing more written.")
            busy = sum(1 for h in pub if h.get("state") == "busy")
            if pub and first_worker is None:
                first_worker = t
            if len(finished) == len(jids) and all_done is None:
                all_done = t
            rows.append({"date": now_iso(), "region": CFG["REGION"], "machine_type": CFG["PUBLIC_MACHINE"],
                         "worker_kind": kind or "real", "run": run, "t_s": t, "q_public": q["public"],
                         "q_confidential": q["confidential"], "q_private": q["private"], "workers_public": len(pub),
                         "busy_public": busy, "vms_requested_public": mig.value, "jobs_done": len(finished),
                         "jobs_total": len(jids)})
            if all_done is not None and mig.value == 0 and not pub:
                back_zero = t
                break
            st.update(f"jobs {len(finished)}/{len(jids)} | queue {q['public']} | workers {len(pub)} ({busy} busy) | VMs {mig.value}")
            time.sleep(2)
        st.done(f"run {run}: first worker {first_worker} s, all done {all_done} s, back to zero {back_zero} s")
        checks = [verify_receipt(http, jid, "hash_loop") for jid, s in finished.items() if s in DONE]
        n_valid = sum(v for v, _ in checks)
        if n_valid != len(checks):
            print(f"run {run}: only {n_valid}/{len(checks)} receipts verify ({checks[:1]}): run NOT written")
            continue
        append_rows(RESULTS / "e4_burst_samples.csv", SAMPLE_COLS, rows)
        append_rows(RESULTS / "e4_burst_summary.csv", SUMMARY_COLS, [{
            "date": now_iso(), "region": CFG["REGION"], "machine_type": CFG["PUBLIC_MACHINE"], "worker_kind": kind or "real",
            "run": run, "jobs": a.jobs, "loops": a.loops, "segment_po2": a.po2, "first_public_worker_s": first_worker,
            "all_done_s": all_done, "back_to_zero_s": back_zero,
            "jobs_failed": sum(1 for s in finished.values() if s in FAILED), "receipts_valid": n_valid}])
    mig.stop = True
    set_mode(http, "hybrid")
    print("rows in bench/results/e4_burst_*.csv; graphs: .venv/bin/python bench/plot.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
