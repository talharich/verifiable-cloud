#!/usr/bin/env python3
"""E1 Scaling: one 32-segment hash-loop job on 1, 2, 4, 6 public workers, 3 runs each.

  .venv/bin/python bench/e1_scaling.py [--workers 1 2 4 6] [--runs 3] [--loops 3500] [--po2 19]

- 3500 loops at segment_po2 19 = 32 segments (Part 1's Day 1 run, MORNING_REPORT section 2).
- Before each config: resize vc-public to N and wait until N real public workers are idle.
- Submits the job via POST /jobs (sensitivity low -> public pool), polls GET /jobs/{id} until done,
  reads GET /jobs/{id}/cost. Raw rows -> bench/results/e1_scaling.csv. Resizes to 0 at the end.
- Needs: the control API up, REAL worker image, autoscaler STOPPED (it would resize the pool).
- Sets the scheduler to all_public for the run (POST /admin/mode/all_public) and back to hybrid
  at the end, so low jobs can't be upgraded to idle private workers mid-experiment.
- A row is written only if the job's final receipt verifies with vc-verify (dev mode off): a
  dev-mode (fake) proof can never become a result.
Rough time: with ~2 min per segment, 1 worker is about an hour per run. Leave it running (nohup).
"""
from __future__ import annotations

import argparse
import sys
import time

import httpx

from bench_common import (CFG, RESULTS, Status, append_rows, autoscaler_running, first, get_redis, hashloop_input,
                          heartbeats, job_cost, now_iso, refuse_stub, require_api, resize_public, set_mode, status_of,
                          submit, verify_receipt, wait_jobs)

COLUMNS = ["date", "region", "machine_type", "worker_kind", "workers", "run", "job_id", "program", "loops",
           "segment_po2", "segments", "pool", "status", "receipt", "wall_s", "proof_s", "cost_usd"]
OUT = RESULTS / "e1_scaling.csv"


def wait_public_workers(n: int, timeout: float = 1200) -> None:
    r = get_redis(CFG)
    st = Status(timeout, f"waiting for {n} idle public worker(s): ")
    while st.elapsed() < timeout:
        pub = [h for h in heartbeats(r) if h.get("pool") == "public"]
        idle = [h for h in pub if h.get("state") == "idle"]
        if len(pub) == n and len(idle) == n:
            st.done(f"{n} public worker(s) ready")
            return
        st.update(f"{len(pub)} alive, {len(idle)} idle")
        time.sleep(3)
    sys.exit(f"STOP: {n} public workers did not come up in {timeout:.0f} s")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4, 6])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--loops", type=int, default=3500)
    ap.add_argument("--po2", type=int, default=19)
    ap.add_argument("--job-timeout", type=float, default=3 * 3600)
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()

    http = httpx.Client()
    require_api(http)
    if autoscaler_running():
        sys.exit("STOP: the autoscaler is running and would resize the pool under this test. Stop it first.")
    refuse_stub("public")
    est = max(a.workers) * float(CFG.get("EST_PUBLIC_USD_PER_HOUR") or 0.08)
    print(f"E1 will run up to {max(a.workers)} x {CFG['PUBLIC_MACHINE']} Spot VMs (about ${est:.2f}/hour at the top config, estimate) "
          f"for {len(a.workers)} configs x {a.runs} runs.")
    if not a.yes and input("Go? [y/N] ").strip().lower() not in ("y", "yes"):
        return 1

    set_mode(http, "all_public")
    try:
        for n in a.workers:
            resize_public(n)
            wait_public_workers(n)
            for run in range(1, a.runs + 1):
                refuse_stub("public")
                t0 = time.time()
                jid = submit(http, "hash_loop", hashloop_input(a.loops), "low", a.po2)
                print(f"[{n} workers, run {run}/{a.runs}] job {jid} submitted")
                fin = wait_jobs(http, [jid], a.job_timeout, f"{n} workers run {run}: ")
                j = fin.get(jid, {"status": "timeout"})
                c = job_cost(http, jid)
                valid, kind = verify_receipt(http, jid, "hash_loop") if status_of(j) == "done" else (False, "no receipt")
                if status_of(j) == "done" and not valid:
                    print(f"  receipt did not verify ({kind}): row NOT written")
                    continue
                row = {
                    "date": now_iso(), "region": CFG["REGION"], "machine_type": CFG["PUBLIC_MACHINE"],
                    "worker_kind": "real", "workers": n, "run": run, "job_id": jid, "program": "hash_loop",
                    "loops": a.loops, "segment_po2": a.po2,
                    "segments": first(j, "n_segments", "segments"), "pool": j.get("pool"),
                    "status": status_of(j) or "timeout", "receipt": f"VALID {kind}" if valid else "none",
                    "wall_s": round(j["_wall_done"] - t0, 2) if "_wall_done" in j else None,
                    "proof_s": first(c, "proof_time_s", "proof_s", "proof_time") or first(j, "proof_time_s", "proof_s"),
                    "cost_usd": first(c, "cost_usd", "cost", "total_cost"),
                }
                append_rows(OUT, COLUMNS, [row])
                print(f"  -> {row['status']}, wall {row['wall_s']} s, proof {row['proof_s']} s, cost {row['cost_usd']}")
    finally:
        set_mode(http, "hybrid")
        print("resizing vc-public to 0")
        resize_public(0)
    print(f"rows in {OUT.relative_to(RESULTS.parent.parent)}; graphs: .venv/bin/python bench/plot.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
