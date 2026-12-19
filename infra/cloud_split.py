#!/usr/bin/env python3
"""Distributed proving speedup from two runs of the SAME split job (1 worker vs N workers), from their task CSVs.

    .venv/bin/python infra/cloud_split.py OUT_DIR split_1worker split_3worker 3

Inputs: OUT_DIR/<run>_tasks.csv and <run>_jobs.csv (infra/cloud_jobs.py). Writes OUT_DIR/split_speedup.csv (one
row per run) and split_speedup.md (per-chunk table + speedup = time(1) / time(N), efficiency = speedup / N).
"Critical path" = the time the job would take with unlimited workers: execute + one chunk prove + the joins that
must follow each other + finalize (measured on the N-worker run).
"""
import csv
import sys
from pathlib import Path

D = Path(sys.argv[1])
RUNS = sys.argv[2:4]
N = int(sys.argv[4])


def load(run):
    tasks = list(csv.DictReader(open(D / f"{run}_tasks.csv")))
    job = next(csv.DictReader(open(D / f"{run}_jobs.csv")))
    return tasks, job


def f(x):
    return float(x) if x not in ("", None) else 0.0


def main():
    rows, md = [], []
    for run in RUNS:
        tasks, job = load(run)
        done = [t for t in tasks if t["status"] == "done"]
        ex = [t for t in done if t["kind"] == "execute"]
        pr = sorted([t for t in done if t["kind"] == "prove"], key=lambda t: t["chunks"])
        jn = [t for t in done if t["kind"] == "join"]
        fi = [t for t in done if t["kind"] == "finalize"]
        lost = [t for t in tasks if t["status"] != "done"]
        prove_s = [f(t["run_s"]) for t in pr]
        first_prove_start = min(f(t["s_after_submit_start"]) for t in pr)
        last_prove_end = max(f(t["s_after_submit_end"]) for t in pr)
        rows.append({
            "run": run, "job_id": job["job_id"], "workers_in_pool": 1 if run == RUNS[0] else N,
            "workers_that_proved": len({t["worker"] for t in pr}), "chunks": len(pr), "segments": job["segments"],
            "execute_s": round(sum(f(t["run_s"]) for t in ex), 1),
            "prove_s_per_chunk": " ".join(f"{s:.1f}" for s in prove_s),
            "prove_s_sum": round(sum(prove_s), 1),
            "prove_phase_wall_s": round(last_prove_end - first_prove_start, 1),
            "joins": len(jn), "join_s_each": " ".join(f"{f(t['run_s']):.1f}" for t in jn),
            "join_s_sum": round(sum(f(t["run_s"]) for t in jn), 1),
            "finalize_s": round(sum(f(t["run_s"]) for t in fi), 1),
            "submit_to_receipt_s": f(job["job_s"]), "verify": job["verify"], "dev_mode": job["dev_mode"],
            "requeued_or_lost_tasks": len(lost),
        })
        md.append(f"\n### {run} (`{job['job_id']}`, {rows[-1]['workers_in_pool']} worker(s) in the pool)\n")
        md.append("| Task | Chunks | Worker | Attempt | Start (s after submit) | End (s after submit) | Run time (s) |")
        md.append("|---|---|---|---|---|---|---|")
        for t in sorted(tasks, key=lambda t: f(t["s_after_submit_start"]) or 1e9):
            md.append(f"| {t['kind']} | {t['chunks']} | {t['worker']} | {t['attempt']} | {t['s_after_submit_start']} | "
                      f"{t['s_after_submit_end']} | {t['run_s']} |")
    a, b = rows
    speed = a["submit_to_receipt_s"] / b["submit_to_receipt_s"]
    for r in rows:
        r["speedup_vs_1worker"] = round(a["submit_to_receipt_s"] / r["submit_to_receipt_s"], 2)
        r["efficiency"] = round(r["speedup_vs_1worker"] / r["workers_in_pool"], 2)
    with open(D / "split_speedup.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    head = ["| | " + " | ".join(r["run"] for r in rows) + " |", "|---|" + "---|" * len(rows)]
    for k in rows[0]:
        if k != "run":
            head.append(f"| {k} | " + " | ".join(str(r[k]) for r in rows) + " |")
    text = "\n".join(head) + "\n" + "\n".join(md) + "\n"
    (D / "split_speedup.md").write_text(text)
    print(text)
    print(f"speedup {speed:.2f}x, efficiency {speed / N:.2f}")


if __name__ == "__main__":
    main()
