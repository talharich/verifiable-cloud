#!/usr/bin/env python3
"""One REAL job through the laptop's control API, measured (Part 3, single test run, not a benchmark).

    .venv/bin/python infra/local_real_run.py --program hash_loop --input FILE --sensitivity high \
        --label hashloop_400 [--out infra/results/local_real_run.csv]

What it does, in order:
  1. refuses to start if a compose worker has RISC0_DEV_MODE set to anything but 0 (real proofs only);
  2. POST /jobs (input as given, segment_po2 19), then polls GET /jobs/{id} every 0.5 s;
  3. meanwhile, every 5 s: `docker stats` of each compose worker container (CPU, memory) and the list of
     objects MinIO holds for this job (read inside the MinIO container, so segments are seen before the
     control plane deletes them at the end: graph.py keeps only receipt + journal);
  4. when the job is done: GET /jobs/{id}/receipt (the clock stops here: "submit to receipt"), saves the
     receipt, runs vc-verify (from the worker image: infra/.run/vc/, extract_verifier.sh) with the image's
     programs.json, dev mode explicitly off;
  5. reads the job's tasks from the control plane's SQLite (read only) and appends one row per task plus
     one row for the whole job to the CSV; samples go to <out stem>_samples.csv, the MinIO listing and the
     worker log to infra/results/logs/.

CPU columns: docker's CPU % is per thread (100 = one thread busy, this laptop has `nproc` threads), so
both are written: cpu_*_pct_of_1_thread (docker's number) and cpu_*_pct_of_machine (= that / threads).
Memory is the container's own usage (docker stats), in GiB. Per-task values use the samples taken
between the task's start and end (a task shorter than 5 s may have none: empty cells).
Live status line on stderr; nothing secret is printed or written.
"""
from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent.parent
INFRA = REPO / "infra"
API = os.environ.get("CONTROL_API", "http://127.0.0.1:8000")
DB = INFRA / ".run" / "control-data" / "vc.db"
VC = INFRA / ".run" / "vc"
SAMPLE_S = 5.0
THREADS = os.cpu_count() or 1
UNITS = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30, "TiB": 2**40,
         "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}


def sh(*cmd: str, timeout: float = 60) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True).stdout


def worker_containers() -> list[str]:
    out = sh("docker", "ps", "--filter", "label=com.docker.compose.project=vc",
             "--filter", "label=com.docker.compose.service=worker", "--format", "{{.Names}}")
    return sorted(out.split())


def worker_env(name: str) -> dict[str, str]:
    env = json.loads(sh("docker", "inspect", name, "--format", "{{json .Config.Env}}"))
    return dict(e.split("=", 1) for e in env if "=" in e)


def to_bytes(s: str) -> float:
    m = re.match(r"([\d.]+)\s*([A-Za-z]+)", s.strip())
    return float(m.group(1)) * UNITS[m.group(2)] if m else float("nan")


class Sampler(threading.Thread):
    """Every SAMPLE_S seconds: docker stats of the workers + MinIO objects under the job's prefix."""

    def __init__(self, containers: list[str]):
        super().__init__(daemon=True)
        self.containers, self.samples, self.objects = containers, [], {}
        self.prefix: str | None = None
        self.stop = threading.Event()

    def run(self):
        nxt = time.time()
        while not self.stop.is_set():
            t = time.time()
            try:
                out = sh("docker", "stats", "--no-stream", "--format",
                         "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}", *self.containers, timeout=30)
                for line in out.splitlines():
                    name, cpu, mem = line.split("|")
                    self.samples.append({"ts": round(t, 3), "container": name,
                                         "cpu_pct_of_1_thread": float(cpu.rstrip("%")),
                                         "mem_gib": round(to_bytes(mem.split("/")[0]) / 2**30, 3)})
            except Exception as e:  # keep sampling; note the gap
                self.samples.append({"ts": round(t, 3), "container": "ERROR", "cpu_pct_of_1_thread": "",
                                     "mem_gib": "", "error": str(e)[:200]})
            if self.prefix:
                try:  # MinIO's data dir: one folder per object, holding xl.meta (no `find` in the image: bash glob)
                    out = sh("docker", "exec", "vc-minio-1", "bash", "-c",
                             f"shopt -s globstar nullglob; for f in /data/vc-blobs/{self.prefix}/**/xl.meta; do echo $f; done",
                             timeout=30)
                    for p in out.split():
                        key = p[len("/data/vc-blobs/"):-len("/xl.meta")]
                        self.objects.setdefault(key, round(t, 3))
                except subprocess.CalledProcessError:
                    pass  # prefix not created yet / already deleted
            nxt += SAMPLE_S
            self.stop.wait(max(0.0, nxt - time.time()))


def stats(samples: list[dict], container: str | None, t0: float | None, t1: float | None) -> dict:
    s = [x for x in samples if x["container"] != "ERROR" and (container is None or x["container"] == container)
         and (t0 is None or t0 <= x["ts"] <= t1)]
    if not s:
        return {"n_samples": 0, "cpu_avg_pct_of_1_thread": "", "cpu_peak_pct_of_1_thread": "",
                "cpu_avg_pct_of_machine": "", "cpu_peak_pct_of_machine": "", "mem_peak_gib": ""}
    cpu = [x["cpu_pct_of_1_thread"] for x in s]
    avg, peak = sum(cpu) / len(cpu), max(cpu)
    return {"n_samples": len(s), "cpu_avg_pct_of_1_thread": round(avg, 1), "cpu_peak_pct_of_1_thread": round(peak, 1),
            "cpu_avg_pct_of_machine": round(avg / THREADS, 1), "cpu_peak_pct_of_machine": round(peak / THREADS, 1),
            "mem_peak_gib": max(x["mem_gib"] for x in s)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--program", required=True)
    ap.add_argument("--input", required=True)
    ap.add_argument("--sensitivity", required=True, choices=["high", "medium", "low"])
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", default=str(INFRA / "results" / "local_real_run.csv"))
    ap.add_argument("--timeout", type=float, default=3600)
    a = ap.parse_args()

    out = Path(a.out)
    logs = out.parent / "logs"
    rdir = out.parent / "receipts"
    for d in (logs, rdir):
        d.mkdir(parents=True, exist_ok=True)

    containers = worker_containers()
    if not containers:
        sys.exit("no compose worker container running")
    for c in containers:
        env = worker_env(c)
        if env.get("RISC0_DEV_MODE", "0") not in ("", "0"):
            sys.exit(f"{c} has RISC0_DEV_MODE={env['RISC0_DEV_MODE']}: refusing (real runs only)")
    image = sh("docker", "inspect", containers[0], "--format", "{{.Config.Image}}").strip()

    sampler = Sampler(containers)
    sampler.start()
    time.sleep(SAMPLE_S + 1)  # one idle sample before the job
    body = {"program": a.program, "sensitivity": a.sensitivity, "segment_po2": 19,
            "input_b64": base64.b64encode(Path(a.input).read_bytes()).decode()}
    t_submit = time.time()
    r = httpx.post(f"{API}/jobs", json=body, timeout=60)
    r.raise_for_status()
    job_id, pool = r.json()["job_id"], r.json()["pool"]
    sampler.prefix = f"{pool}/jobs/{job_id}"
    print(f"submitted {job_id} -> pool {pool}", file=sys.stderr)
    status_file = INFRA / ".run" / "local_real_run.status"

    while True:
        st = httpx.get(f"{API}/jobs/{job_id}", timeout=30).json()
        el = time.time() - t_submit
        line = f"{a.label} {job_id} {st['status']} {el:6.0f}s tasks {st['tasks']}"
        status_file.write_text(line + "\n")
        print("\r" + line.ljust(110), end="", file=sys.stderr, flush=True)
        if st["status"] in ("done", "failed", "cancelled") or el > a.timeout:
            break
        time.sleep(0.5)
    print(file=sys.stderr)

    rc = httpx.get(f"{API}/jobs/{job_id}/receipt", timeout=60)
    t_receipt = time.time()
    time.sleep(SAMPLE_S + 1)  # one sample after
    sampler.stop.set()
    sampler.join()

    verify = {"result": "NO RECEIPT", "detail": f"job {st['status']}: {st.get('error')}"}
    rpath = rdir / f"{a.label}_{job_id}.receipt.bin"
    if rc.status_code == 200:
        rpath.write_bytes(base64.b64decode(rc.json()["receipt_b64"]))
        env = {k: v for k, v in os.environ.items() if k != "RISC0_DEV_MODE"}
        env["RISC0_DEV_MODE"] = "0"
        p = subprocess.run([str(VC / "vc-verify"), str(rpath), "--program", a.program,
                            "--programs", str(VC / "programs.json"), "--json"],
                           capture_output=True, text=True, env=env)
        verify = {"result": "VALID" if p.returncode == 0 else "INVALID",
                  "detail": (p.stdout.strip() or p.stderr.strip())[:500]}
        (logs / f"{a.label}_{job_id}_verify.txt").write_text(
            f"$ RISC0_DEV_MODE=0 vc-verify {rpath.name} --program {a.program} --programs infra/.run/vc/programs.json --json\n"
            f"exit {p.returncode}\n{p.stdout}{p.stderr}")

    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    job = dict(con.execute("select * from job where id=?", (job_id,)).fetchone())
    tasks = [dict(t) for t in con.execute("select * from task where job_id=? order by queued_at", (job_id,))]
    events = [dict(e) for e in con.execute("select ts, kind, message from event where job_id=? order by ts", (job_id,))]
    con.close()

    # worker log for the job's window (keys only; the worker never logs secrets, masked anyway)
    for c in containers:
        lg = subprocess.run(["docker", "logs", "--since", str(int(t_submit) - 5), "--until", str(int(t_receipt) + 5), c],
                            capture_output=True, text=True).stdout
        lg += subprocess.run(["docker", "logs", "--since", str(int(t_submit) - 5), "--until", str(int(t_receipt) + 5), c],
                             capture_output=True, text=True).stderr
        lg = re.sub(r"(redis://[^:/@]+:)[^@]+@", r"\1***@", lg)
        (logs / f"{a.label}_{job_id}_{c}.log").write_text(lg)
    (logs / f"{a.label}_{job_id}_minio_objects.txt").write_text(
        f"# objects seen in MinIO under {sampler.prefix}/ (bucket vc-blobs), sampled every {SAMPLE_S:.0f} s while the job ran,\n"
        "# with the first time each was seen (Unix s). The control plane deletes all but receipt + journal at the end.\n"
        + "".join(f"{t}\t{k}\n" for k, t in sorted(sampler.objects.items(), key=lambda kv: (kv[1], kv[0]))))
    (logs / f"{a.label}_{job_id}_events.txt").write_text(
        "".join(f"{e['ts']:.3f}\t{e['kind']}\t{e['message']}\n" for e in events))

    samples_csv = out.with_name(out.stem + "_samples.csv")
    new = not samples_csv.exists()
    with open(samples_csv, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["label", "mode", "job_id", "ts", "container", "cpu_pct_of_1_thread", "mem_gib", "error"])
        if new:
            w.writeheader()
        for s in sampler.samples:
            w.writerow({"label": a.label, "mode": "real", "job_id": job_id, "error": "", **s})

    machine = f"laptop (WSL2 Docker Desktop, {THREADS} threads)"
    fields = ["label", "mode", "job_id", "program", "sensitivity", "pool", "row", "segments", "worker_id", "machine",
              "attempt", "status", "dev_mode", "seconds", "started_at", "ended_at", "output_key",
              "n_samples", "cpu_avg_pct_of_1_thread", "cpu_peak_pct_of_1_thread", "cpu_avg_pct_of_machine",
              "cpu_peak_pct_of_machine", "mem_peak_gib", "verify", "image"]
    rows = []
    for t in tasks:
        seg = "" if t["lo"] is None else (str(t["lo"]) if t["lo"] == t["hi"] else f"{t['lo']}-{t['hi']}")
        cont = next((c for c in containers if t["worker_id"] and t["worker_id"].endswith(c.split("-")[-1])), None)
        dur = round(t["ended_at"] - t["started_at"], 2) if t["started_at"] and t["ended_at"] else ""
        rows.append({"row": f"task:{t['kind']}", "segments": seg, "worker_id": t["worker_id"], "attempt": t["attempt"],
                     "status": t["status"], "dev_mode": t["dev_mode"], "seconds": dur,
                     "started_at": t["started_at"], "ended_at": t["ended_at"], "output_key": t["output_key"],
                     **stats(sampler.samples, None if len(containers) == 1 else cont, t["started_at"], t["ended_at"])})
    rows.append({"row": "job:submit_to_receipt", "segments": job["n_segments"], "worker_id": "",
                 "attempt": "", "status": job["status"], "dev_mode": job["dev_mode"],
                 "seconds": round(t_receipt - t_submit, 2), "started_at": round(t_submit, 3),
                 "ended_at": round(t_receipt, 3), "output_key": job["receipt_key"],
                 **stats(sampler.samples, None, t_submit, t_receipt), "verify": verify["result"]})
    new = not out.exists()
    with open(out, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            f.write("# Part 3 single test runs on the laptop (NOT benchmarks). mode=real: RISC0_DEV_MODE=0, real proofs.\n"
                    "# Columns explained in infra/results/README_local_real_run.md\n")
            w.writeheader()
        for row in rows:
            w.writerow({"label": a.label, "mode": "real", "job_id": job_id, "program": a.program,
                        "sensitivity": a.sensitivity, "pool": pool, "machine": machine, "image": image,
                        "verify": row.pop("verify", ""), **{k: v for k, v in row.items()}})
    summary = {"job_id": job_id, "status": job["status"], "dev_mode": job["dev_mode"], "segments": job["n_segments"],
               "submit_to_receipt_s": round(t_receipt - t_submit, 2),
               "control_plane_s": round((job["finished_at"] or 0) - job["created_at"], 2), "verify": verify,
               "objects_seen": len(sampler.objects), "task_dev_modes": sorted({str(t["dev_mode"]) for t in tasks})}
    print(json.dumps(summary, indent=1))
    status_file.write_text(f"{a.label} {job_id} FINISHED {job['status']} verify={verify['result']}\n")


if __name__ == "__main__":
    main()
