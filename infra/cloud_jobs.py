#!/usr/bin/env python3
"""Submit a batch of REAL jobs to the laptop's control API, wait for them, verify every receipt (Part 3, cloud runs).

    .venv/bin/python infra/cloud_jobs.py --scenario low --low 2 --high 1 --out-dir infra/results/cloud_20261219

Jobs: --program (default agent_safety_check) with --input (default bench/inputs/agent_safety_check.bin, the honest
rent transfer). --low N jobs with sensitivity low (-> public pool, the cloud VMs), --medium K (-> confidential pool),
--high M (-> private pool, the laptop). --attach JOB_ID adds a job submitted earlier (any program) to the run.
Also writes <scenario>_tasks.csv: one row per task (execute / prove of one chunk / join / finalize), with its worker
and times.
Polls GET /jobs/{id} every 1 s with a live status line. Afterwards, per job, from the control plane's SQLite (read
only): pool, status, dev_mode, segments, created/finished time, which workers ran its tasks, prove seconds,
attempts; receipt from GET /jobs/{id}/receipt, checked with the worker image's vc-verify (infra/.run/vc/) and the
committed guests/programs.json, RISC0_DEV_MODE removed. Writes <out-dir>/<scenario>_jobs.csv (one row per job),
<out-dir>/<scenario>_summary.json and appends the jobs' control-plane events to <out-dir>/logs/<scenario>_events.txt.
Exit code 1 if any job is not done, not VALID, or not dev_mode false.
"""
from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import sqlite3
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent.parent
API = os.environ.get("CONTROL_API", "http://127.0.0.1:8000")
DB = REPO / "infra/.run/control-data/vc.db"
VC = REPO / "infra/.run/vc/vc-verify"
PROGRAMS = REPO / "guests/programs.json"
FINAL = ("done", "failed", "cancelled")


def submit(sens: str, program: str, inp: Path) -> dict:
    r = httpx.post(f"{API}/jobs", timeout=30, json={"program": program, "sensitivity": sens,
                                                    "input_b64": base64.b64encode(inp.read_bytes()).decode()})
    r.raise_for_status()
    return {**r.json(), "sensitivity": sens, "submitted_at": time.time()}


def verify(job_id: str, program: str, rdir: Path) -> tuple[str, str]:
    r = httpx.get(f"{API}/jobs/{job_id}/receipt", timeout=60)
    if r.status_code != 200:
        return "NO RECEIPT", r.text[:200]
    p = rdir / f"{job_id}.receipt.bin"
    p.write_bytes(base64.b64decode(r.json()["receipt_b64"]))
    env = {k: v for k, v in os.environ.items() if k != "RISC0_DEV_MODE"}
    out = subprocess.run([str(VC), str(p), "--program", program, "--programs", str(PROGRAMS), "--json"],
                         capture_output=True, text=True, env=env)
    try:
        j = json.loads(out.stdout.strip().splitlines()[-1])
        o = j.get("output")
        detail = (f"approve={o['approve']} " if isinstance(o, dict) and "approve" in o else "") + \
            f"dev_mode_verifier={j.get('dev_mode_verifier')}"
    except Exception:
        detail = (out.stdout + out.stderr).strip()[:200]
    return ("VALID" if out.returncode == 0 else "INVALID"), detail


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--low", type=int, default=0)
    ap.add_argument("--high", type=int, default=0)
    ap.add_argument("--medium", type=int, default=0)
    ap.add_argument("--program", default="agent_safety_check")
    ap.add_argument("--input", default=str(REPO / "bench/inputs/agent_safety_check.bin"))
    ap.add_argument("--attach", action="append", default=[], help="existing job id to include")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--timeout", type=float, default=2400)
    a = ap.parse_args()
    out = Path(a.out_dir); (out / "logs").mkdir(parents=True, exist_ok=True)
    rdir = out / "receipts"; rdir.mkdir(exist_ok=True)

    t0 = time.time()
    inp = Path(a.input)
    con0 = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    jobs = [{"job_id": j, "sensitivity": con0.execute("select sensitivity from job where id=?", (j,)).fetchone()[0],
             "attached": True} for j in a.attach]
    con0.close()
    jobs += [submit("high", a.program, inp) for _ in range(a.high)] + [submit("medium", a.program, inp) for _ in range(a.medium)] \
        + [submit("low", a.program, inp) for _ in range(a.low)]
    print(f"{a.scenario}: submitted {len(jobs) - len(a.attach)} {a.program} jobs ({a.low} low, {a.medium} medium, "
          f"{a.high} high) + {len(a.attach)} attached at {time.strftime('%H:%M:%S')}", flush=True)
    st = {}
    while True:
        st = {j["job_id"]: httpx.get(f"{API}/jobs/{j['job_id']}", timeout=30).json() for j in jobs}
        done = sum(s["status"] in FINAL for s in st.values())
        running = sum(s["status"] == "running" for s in st.values())
        w = httpx.get(f"{API}/workers", timeout=30).json()
        pw = sum(x["pool"] == "public" for x in w); busy = sum(x["state"] == "busy" for x in w)
        print(f"\r  [{time.time() - t0:6.0f}s] jobs finished {done}/{len(jobs)}, running {running} | workers alive: "
              f"public {pw}, confidential {sum(x['pool'] == 'confidential' for x in w)}, "
              f"private {sum(x['pool'] == 'private' for x in w)}, busy {busy}      ", end="", flush=True)
        if done == len(jobs) or time.time() - t0 > a.timeout:
            break
        time.sleep(1)
    t_end = time.time()
    print(flush=True)

    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True); con.row_factory = sqlite3.Row
    rows, trows, ok = [], [], True
    for j in jobs:
        jid = j["job_id"]
        job = dict(con.execute("select * from job where id=?", (jid,)).fetchone())
        tasks = [dict(t) for t in con.execute("select * from task where job_id=? order by queued_at", (jid,))]
        prove = [t for t in tasks if t["kind"] == "prove"]
        for t in tasks:
            trows.append({"job_id": jid, "task_id": t["id"], "kind": t["kind"], "chunks": f"{t['lo']}-{t['hi']}",
                          "worker": t["worker_id"] or "", "attempt": t["attempt"], "status": t["status"],
                          "dev_mode": t["dev_mode"],
                          "start_local": time.strftime("%H:%M:%S", time.localtime(t["started_at"])) if t["started_at"] else "",
                          "end_local": time.strftime("%H:%M:%S", time.localtime(t["ended_at"])) if t["ended_at"] else "",
                          "run_s": round(t["ended_at"] - t["started_at"], 1) if t["started_at"] and t["ended_at"] else "",
                          "s_after_submit_start": round(t["started_at"] - job["created_at"], 1) if t["started_at"] else "",
                          "s_after_submit_end": round(t["ended_at"] - job["created_at"], 1) if t["ended_at"] else ""})
        v, detail = verify(jid, job["program"], rdir) if job["status"] == "done" else ("NO RECEIPT", job.get("error") or job["status"])
        dm_tasks = sorted({str(t["dev_mode"]) for t in tasks})
        good = job["status"] == "done" and v == "VALID" and job["dev_mode"] == 0 and dm_tasks == ["0"]
        ok &= good
        rows.append({
            "scenario": a.scenario, "mode": "real", "job_id": jid, "program": job["program"], "cycles": job["cycles"], "sensitivity": j["sensitivity"], "pool": job["pool"],
            "status": job["status"], "dev_mode": job["dev_mode"], "task_dev_modes": " ".join(dm_tasks),
            "segments": job["n_segments"],
            "workers": " ".join(sorted({t["worker_id"] or "" for t in tasks})),
            "prove_worker": " ".join(t["worker_id"] or "" for t in prove),
            "prove_s": " ".join(f"{t['ended_at'] - t['started_at']:.1f}" for t in prove if t["started_at"] and t["ended_at"]),
            "attempts_max": max(t["attempt"] for t in tasks),
            "created_at": round(job["created_at"], 3), "finished_at": round(job["finished_at"] or 0, 3),
            "queue_wait_s": round(min((t["started_at"] or job["created_at"]) for t in tasks) - job["created_at"], 1),
            "job_s": round((job["finished_at"] or t_end) - job["created_at"], 1),
            "verify": v, "verify_detail": detail})
        with open(out / "logs" / f"{a.scenario}_events.txt", "a") as f:
            for e in con.execute("select ts, kind, message from event where job_id=? order by ts", (jid,)):
                f.write(f"{e['ts']:.3f}\t{time.strftime('%H:%M:%S', time.localtime(e['ts']))}\t{e['kind']}\t{e['message']}\n")
    con.close()

    with open(out / f"{a.scenario}_tasks.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(trows[0]))
        w.writeheader(); w.writerows(trows)
    path = out / f"{a.scenario}_jobs.csv"
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader(); w.writerows(rows)
    low = [r for r in rows if r["sensitivity"] == "low"]
    times = [r["job_s"] for r in low if r["status"] == "done"]
    all_t = [r["job_s"] for r in rows if r["status"] == "done"]
    first, last = min(r["created_at"] for r in rows), max(r["finished_at"] for r in rows)
    summary = {
        "scenario": a.scenario, "jobs_in": len(rows), "low_in": len(low), "high_in": a.high,
        "jobs_done": sum(r["status"] == "done" for r in rows), "all_valid": all(r["verify"] == "VALID" for r in rows),
        "all_dev_mode_false": all(r["dev_mode"] == 0 for r in rows),
        "placement": {r["sensitivity"]: sorted({x["pool"] for x in rows if x["sensitivity"] == r["sensitivity"]}) for r in rows},
        "low_job_s_min": min(times, default=None), "low_job_s_avg": round(statistics.mean(times), 1) if times else None,
        "low_job_s_max": max(times, default=None),
        "job_s_all": all_t, "jobs": {r["job_id"]: {"pool": r["pool"], "job_s": r["job_s"], "verify": r["verify"],
                                                 "segments": r["segments"]} for r in rows},
        "total_s_first_submit_to_last_done": round(last - first, 1),
        "throughput_jobs_per_min": round(len(rows) / ((last - first) / 60), 2) if last > first else None,
        "public_workers_used": sorted({wk for r in low for wk in r["workers"].split() if wk}),
        "workers_used": sorted({wk for r in rows for wk in r["workers"].split() if wk}),
        "window": [round(first, 3), round(last, 3)],
    }
    (out / f"{a.scenario}_summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
