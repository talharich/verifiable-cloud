#!/usr/bin/env python3
"""VM CPU and memory of the vc-* cloud VMs from the Cloud Monitoring API, for one time window (Part 3).

    .venv/bin/python infra/cloud_metrics.py --scenario normal --start 1797690000 --end 1797690900 --out-dir DIR

Metrics (Google's hypervisor-side metrics, no agent on the VM needed; sampled by GCP every 60 s):
  compute.googleapis.com/instance/cpu/utilization        share of the VM's vCPUs in use (0..1) -> percent
  compute.googleapis.com/instance/memory/balloon/ram_used memory the guest uses, bytes -> GiB (empty if GCP reports none)
Writes <out-dir>/<scenario>_vm_metrics.csv (one row per VM per sample) and <scenario>_vm_metrics_summary.csv
(per VM: samples, CPU avg/peak %, memory peak GiB). Token from `gcloud auth print-access-token` (kept in memory).
Monitoring data arrives with a delay of a few minutes: run it ~4 min after the window ends.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import subprocess
from collections import defaultdict
from pathlib import Path

import httpx

PROJECT = os.environ.get("PROJECT_ID", "verifiable-cloud")
METRICS = {"cpu_pct": "compute.googleapis.com/instance/cpu/utilization",
           "mem_used_gib": "compute.googleapis.com/instance/memory/balloon/ram_used"}


def iso(t: float) -> str:
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch(token: str, metric: str, start: float, end: float) -> dict:
    out, page = defaultdict(dict), None
    while True:
        params = {"filter": f'metric.type="{metric}" AND resource.type="gce_instance" AND metric.labels.instance_name = starts_with("vc-")',
                  "interval.startTime": iso(start - 60), "interval.endTime": iso(end + 60)}
        if page:
            params["pageToken"] = page
        r = httpx.get(f"https://monitoring.googleapis.com/v3/projects/{PROJECT}/timeSeries", params=params,
                      headers={"Authorization": f"Bearer {token}"}, timeout=60)
        r.raise_for_status()
        j = r.json()
        for ts in j.get("timeSeries", []):
            name = ts["metric"]["labels"].get("instance_name") or ts["resource"]["labels"].get("instance_id")
            for p in ts["points"]:
                t = p["interval"]["endTime"]
                v = p["value"].get("doubleValue", p["value"].get("int64Value"))
                out[name][t] = float(v)
        page = j.get("nextPageToken")
        if not page:
            return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--start", type=float, required=True)
    ap.add_argument("--end", type=float, required=True)
    ap.add_argument("--out-dir", required=True)
    a = ap.parse_args()
    token = subprocess.run(["gcloud", "auth", "print-access-token"], capture_output=True, text=True, check=True).stdout.strip()
    data = {k: fetch(token, m, a.start, a.end) for k, m in METRICS.items()}
    out = Path(a.out_dir)
    rows = []
    vms = sorted(set(data["cpu_pct"]) | set(data["mem_used_gib"]))
    for vm in vms:
        for t in sorted(set(data["cpu_pct"].get(vm, {})) | set(data["mem_used_gib"].get(vm, {}))):
            c, m = data["cpu_pct"].get(vm, {}).get(t), data["mem_used_gib"].get(vm, {}).get(t)
            rows.append({"scenario": a.scenario, "vm": vm, "time_utc": t,
                         "cpu_pct": "" if c is None else round(c * 100, 1),
                         "mem_used_gib": "" if m is None else round(m / 2**30, 2)})
    with open(out / f"{a.scenario}_vm_metrics.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["scenario", "vm", "time_utc", "cpu_pct", "mem_used_gib"])
        w.writeheader(); w.writerows(rows)
    summ = []
    for vm in vms:
        c = [r["cpu_pct"] for r in rows if r["vm"] == vm and r["cpu_pct"] != ""]
        m = [r["mem_used_gib"] for r in rows if r["vm"] == vm and r["mem_used_gib"] != ""]
        summ.append({"scenario": a.scenario, "vm": vm, "samples": len(c),
                     "cpu_avg_pct": round(sum(c) / len(c), 1) if c else "", "cpu_peak_pct": max(c) if c else "",
                     "mem_peak_gib": max(m) if m else ""})
    with open(out / f"{a.scenario}_vm_metrics_summary.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["scenario", "vm", "samples", "cpu_avg_pct", "cpu_peak_pct", "mem_peak_gib"])
        w.writeheader(); w.writerows(summ)
    for s in summ:
        print(s)
    print(f"{len(rows)} samples, {len(vms)} VMs")


if __name__ == "__main__":
    main()
