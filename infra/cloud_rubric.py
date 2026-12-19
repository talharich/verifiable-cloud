#!/usr/bin/env python3
"""Rubric 3.3 table (Low / Normal / Peak) from the files of one cloud session, nothing typed in by hand.

    .venv/bin/python infra/cloud_rubric.py infra/results/cloud_20261219

Inputs in that folder: <s>_summary.json + <s>_jobs.csv (infra/cloud_jobs.py), <s>_vm_metrics_summary.csv
(infra/cloud_metrics.py, Cloud Monitoring), timeline.csv (infra/autoscaler/record_live.py, one row per 2 s).
Cost = VM-seconds x the hourly rates in control/config.yaml (rates_usd_per_hour; public 0.102 = e2-standard-4 Spot
0.0966 + Spot IP 0.0025 + 20 GB disk 0.0033, asia-south1, Google Cloud Billing Catalog effective 2026-12-11;
private 0.161 = on-demand e2-standard-4 equivalent for the laptop container, Eisha's stated assumption).
Public VM-seconds = sum over timeline rows in the scenario window of (VMs RUNNING x seconds to the next row): GCP
bills a VM from RUNNING to stopped, so this counts boot, idle and cooldown time too, which is what the bill shows.
Private = the laptop container's busy seconds (its tasks' run times).
Writes rubric_3_3.csv and rubric_3_3.md.
"""
import csv
import json
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
D = Path(sys.argv[1])
RATES = yaml.safe_load((REPO / "control/config.yaml").read_text())["rates_usd_per_hour"]
SCEN = [("low", "Low"), ("normal", "Normal"), ("peak", "Peak")]


def timeline():
    rows = []
    for r in csv.DictReader(l for l in open(D / "timeline.csv") if not l.startswith("#")):
        try:
            rows.append((r["wall_time"], float(r["t_s"]), r))
        except ValueError:
            pass
    return rows


def epoch(wall):
    import datetime as dt
    return dt.datetime.strptime(wall, "%Y-%m-%d %H:%M:%S").timestamp()


def main():
    tl = [(epoch(w), r) for w, _, r in timeline()]
    out = {}
    for s, label in SCEN:
        p = D / f"{s}_summary.json"
        if not p.exists():
            continue
        sm = json.loads(p.read_text())
        jobs = list(csv.DictReader(open(D / f"{s}_jobs.csv")))
        t0, t1 = sm["window"]
        win = [(t, r) for t, r in tl if t0 - 2 <= t <= t1 + 2]
        cols_tl = ["wall_time", "public_queue", "public_vms_target", "public_vms_running", "public_workers_ready",
                   "autoscaler_last_decision"]
        with open(D / f"{s}_timeline.csv", "w", newline="") as f:  # queue + workers over time, this scenario only
            w = csv.writer(f)
            w.writerow(["t_since_submit_s", *cols_tl])
            for t, r in [(t, r) for t, r in tl if t0 - 30 <= t <= t1 + 150]:
                w.writerow([round(t - t0), *(r[c] for c in cols_tl)])
        vm_s, peak_vms, peak_workers, peak_q = 0.0, 0, 0, 0
        for (ta, ra), (tb, _) in zip(win, win[1:]):
            n = int(ra["public_vms_running"] or 0)
            vm_s += n * (tb - ta)
        for _, r in win:
            peak_vms = max(peak_vms, int(r["public_vms_target"] or 0))
            peak_workers = max(peak_workers, int(r["public_workers_ready"] or 0))
            peak_q = max(peak_q, int(r["public_queue"] or 0))
        start_size = int(win[0][1]["public_vms_target"] or 0) if win else ""
        back = "not back to 0 within 5 min"
        for t, r in tl:
            if t <= t1 + 2 or t > t1 + 300:
                continue
            if int(r["public_queue"] or 0) > 0:
                back = f"not back to 0: next test's jobs arrived at {r['wall_time'][11:]}"
                break
            if (r["public_vms_target"] or "") == "0":
                back = f"back to 0 at {r['wall_time'][11:]}"
                break
        priv_s = 0.0
        for j in jobs:
            if j["pool"] == "private":
                priv_s += float(j["job_s"])
        met = list(csv.DictReader(open(D / f"{s}_vm_metrics_summary.csv"))) if (D / f"{s}_vm_metrics_summary.csv").exists() else []
        met = [m for m in met if m["samples"] not in ("", "0")]
        cpu_avg = round(sum(float(m["cpu_avg_pct"]) for m in met) / len(met), 1) if met else ""
        cpu_peak = max((float(m["cpu_peak_pct"]) for m in met), default="")
        mem_peak = max((float(m["mem_peak_gib"]) for m in met if m["mem_peak_gib"]), default="")
        cost_pub = vm_s / 3600 * RATES["public"]
        cost_priv = priv_s / 3600 * RATES["private"]
        out[label] = {
            "users_jobs_submitted": f"{sm['jobs_in']} ({sm['low_in']} low -> public, {sm['high_in']} high -> private)",
            "jobs_processed": f"{sm['jobs_done']}/{sm['jobs_in']} done, all VALID: {sm['all_valid']}, dev_mode false: {sm['all_dev_mode_false']}",
            "cpu": f"public VMs avg {cpu_avg} %, peak {cpu_peak} % (Cloud Monitoring, {len(met)} VMs)",
            "memory": f"peak {mem_peak} GiB per VM (of 16 GiB)",
            "vms_containers": f"public VMs (MIG target): {start_size} at submit -> peak {peak_vms} (max 3) -> {back}; workers alive peak {peak_workers}; private: 1 laptop container; public queue peak {peak_q}",
            "completion_time": f"low jobs min {sm['low_job_s_min']} s, avg {sm['low_job_s_avg']} s, max {sm['low_job_s_max']} s; all jobs {sm['total_s_first_submit_to_last_done']} s",
            "throughput": f"{sm['throughput_jobs_per_min']} jobs/min",
            "cost": f"${cost_pub + cost_priv:.4f} = public {vm_s:.0f} VM-s x ${RATES['public']}/h + private {priv_s:.0f} s x ${RATES['private']}/h",
            "_vm_seconds": round(vm_s), "_private_s": round(priv_s), "_cost_usd": round(cost_pub + cost_priv, 4),
        }
    keys = ["users_jobs_submitted", "jobs_processed", "cpu", "memory", "vms_containers", "completion_time", "throughput", "cost"]
    names = {"users_jobs_submitted": "Users / jobs submitted", "jobs_processed": "Jobs processed", "cpu": "CPU",
             "memory": "Memory", "vms_containers": "VMs / containers", "completion_time": "Completion time",
             "throughput": "Throughput", "cost": "Cost (USD)"}
    cols = [l for _, l in SCEN if l in out]
    with open(D / "rubric_3_3.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["metric", *cols])
        for k in keys:
            w.writerow([names[k], *(out[c][k] for c in cols)])
        w.writerow(["public VM-seconds", *(out[c]["_vm_seconds"] for c in cols)])
        w.writerow(["cost_usd", *(out[c]["_cost_usd"] for c in cols)])
    md = ["| | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
    md += [f"| {names[k]} | " + " | ".join(out[c][k] for c in cols) + " |" for k in keys]
    (D / "rubric_3_3.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
