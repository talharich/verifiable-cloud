#!/usr/bin/env python3
"""Rubric 3.5: measured cost of one cloud session, from GCP's own records + the session's job CSVs.

    .venv/bin/python infra/cloud_cost.py OUT_DIR --since 2026-12-19T15:55:00Z

1. VM lifetimes: Cloud Audit Logs (compute.instances.insert / .delete, last operation step) for every vc-* VM
   since --since. A VM with no delete yet counts to now (run this after teardown so every VM has one).
   VM-seconds = delete time - insert time. That is a little more than GCP bills (billing starts at RUNNING,
   about 20 s after the insert, and stops at STOPPED), so the cost is an upper bound.
2. Rate: control/config.yaml rates_usd_per_hour.public = 0.102 (e2-standard-4 Spot 0.0966 + Spot external IP
   0.0025 + 20 GB pd-balanced 0.0033; Google Cloud Billing Catalog, asia-south1, effective 2026-12-11).
   Private (laptop) priced as an on-demand e2-standard-4 machine, 0.161/h (Eisha's stated assumption).
3. Per proof: measured prove seconds per segment (= one proof unit; agent_safety_check has 1 segment) from every
   VALID job of the session, compared with the A2 report's 55 worker-seconds per proof unit.
Writes OUT_DIR/cost_vms.csv, cost_per_proof.csv, cost_summary.json.
"""
import argparse
import csv
import datetime as dt
import json
import statistics as st
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
RATES = yaml.safe_load((REPO / "control/config.yaml").read_text())["rates_usd_per_hour"]
A2_WORKER_S_PER_UNIT = 55.0


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--since", required=True)
    a = ap.parse_args()
    out = Path(a.out_dir)
    q = ('resource.type="gce_instance" AND operation.last=true AND '
         'protoPayload.methodName:("compute.instances.insert" OR "compute.instances.delete") '
         f'AND protoPayload.resourceName:"vc-" AND timestamp>="{a.since}"')
    raw = subprocess.run(["gcloud", "logging", "read", q, "--project", "verifiable-cloud", "--limit", "1000",
                          "--format=json(timestamp,protoPayload.methodName,protoPayload.resourceName)"],
                         capture_output=True, text=True, check=True).stdout
    ev = sorted((ts(e["timestamp"]), e["protoPayload"]["methodName"].split(".")[-1],
                 e["protoPayload"]["resourceName"].rsplit("/", 1)[-1]) for e in json.loads(raw))
    now = dt.datetime.now(dt.timezone.utc)
    lives, open_ = [], {}
    for t, m, name in ev:
        if m == "insert":
            open_[name] = t
        elif name in open_:
            lives.append((name, open_.pop(name), t, "deleted"))
    lives += [(n, t, now, "STILL RUNNING at report time") for n, t in open_.items()]
    rows = []
    for name, t0, t1, note in sorted(lives, key=lambda x: x[1]):
        s = (t1 - t0).total_seconds()
        pool = "confidential" if name.startswith("vc-conf-") else "public"
        rows.append({"vm": name, "pool": pool, "rate_usd_per_h": RATES[pool], "created_utc": t0.isoformat(timespec="seconds"),
                     "deleted_utc": t1.isoformat(timespec="seconds"), "vm_seconds": round(s, 1),
                     "usd": round(s / 3600 * RATES[pool], 5), "note": note})
    with open(out / "cost_vms.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    vm_s = sum(r["vm_seconds"] for r in rows if r["pool"] == "public")
    conf_s = sum(r["vm_seconds"] for r in rows if r["pool"] == "confidential")

    proofs = []  # (scenario, pool, prove_s, job_s)
    for p in sorted(out.glob("*_jobs.csv")):
        for r in csv.DictReader(open(p)):
            if r.get("verify") == "VALID" and r.get("prove_s") and r.get("dev_mode", "").lower() in ("false", "0"):
                for ps in r["prove_s"].split():
                    proofs.append((r["scenario"], r["pool"], float(ps), float(r["job_s"]),
                                   r.get("program", "agent_safety_check")))
    per = []
    machines = {"public": "e2-standard-4 Spot (GCP)", "confidential": "c2d-standard-4 AMD SEV (GCP)",
                "private": "laptop container (1 worker)"}
    for pool, rate in (("public", RATES["public"]), ("confidential", RATES["confidential"]), ("private", RATES["private"])):
        xs = [x[2] for x in proofs if x[1] == pool and x[4] == "agent_safety_check"]
        if not xs:
            continue  # pool had no agent_safety_check proofs this session
        m = st.mean(xs)
        per.append({"pool": pool, "machine": machines[pool], "program": "agent_safety_check (1 segment)",
                    "valid_proofs": len(xs), "prove_s_min": round(min(xs), 1), "prove_s_avg": round(m, 1),
                    "prove_s_max": round(max(xs), 1), "a2_worker_s_per_unit": A2_WORKER_S_PER_UNIT,
                    "measured_over_a2": round(m / A2_WORKER_S_PER_UNIT, 2), "rate_usd_per_h": rate,
                    "usd_per_proof_at_measured_s": round(m / 3600 * rate, 5),
                    "usd_per_proof_at_a2_55s": round(A2_WORKER_S_PER_UNIT / 3600 * rate, 5)})
    with open(out / "cost_per_proof.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=per[0].keys())
        w.writeheader()
        w.writerows(per)
    pub_jobs = len({(x[0], x[3]) for x in proofs if x[1] == "public"})
    summary = {"vms": len(rows), "public_vm_seconds": round(vm_s), "public_vm_hours": round(vm_s / 3600, 3),
               "rate_public_usd_per_h": RATES["public"], "public_cost_usd": round(vm_s / 3600 * RATES["public"], 4),
               "confidential_vm_seconds": round(conf_s), "rate_confidential_usd_per_h": RATES["confidential"],
               "confidential_cost_usd": round(conf_s / 3600 * RATES["confidential"], 4),
               "total_cost_usd": round(vm_s / 3600 * RATES["public"] + conf_s / 3600 * RATES["confidential"], 4),
               "public_valid_jobs": pub_jobs,
               "billed_usd_per_valid_public_job": round(vm_s / 3600 * RATES["public"] / pub_jobs, 5) if pub_jobs else None,
               "vms_still_running": [r["vm"] for r in rows if r["note"] != "deleted"],
               "rate_source": "control/config.yaml rates_usd_per_hour (Google Cloud Billing Catalog, asia-south1, effective 2026-12-11)",
               "vm_lifetime_source": "Cloud Audit Logs, compute.instances.insert/delete (last operation step)",
               "per_proof": per}
    (out / "cost_summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps({k: v for k, v in summary.items() if k != "per_proof"}, indent=1))
    for r in per:
        print(r)


if __name__ == "__main__":
    main()
