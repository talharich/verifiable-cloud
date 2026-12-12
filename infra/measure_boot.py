#!/usr/bin/env python3
"""Measure public-pool boot-to-ready time.

Resizes vc-public 0 -> 1, times from the resize call until that VM's worker heartbeat appears in
Redis, appends one row, then resizes back to 0 (always, even on Ctrl-C / timeout / error).

  .venv/bin/python infra/measure_boot.py [--yes] [--timeout 900] [--worker-kind stub|real]

Row columns: date, region, machine_type, image_tag, worker_kind, seconds_to_ready
  - real worker image -> bench/results/boot_time.csv   (a result)
  - stub worker image -> infra/results/boot_time_stub.csv (plumbing only; never in bench/results)
Needs: MIG vc-public at size 0 (public_pool.sh up), Redis reachable, the autoscaler NOT running.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vc_common import INFRA, REPO, Status, gcloud, get_redis, heartbeats, load_env  # noqa: E402

MIG = "vc-public"
COLUMNS = ["date", "region", "machine_type", "image_tag", "worker_kind", "seconds_to_ready"]


def mig_instances(cfg) -> list[tuple[str, str]]:
    p = gcloud(["compute", "instance-groups", "managed", "list-instances", MIG, f"--zone={cfg['ZONE']}",
                "--format=value(name.basename(),instanceStatus)"], cfg, check=False)
    rows = []
    for line in (p.stdout or "").splitlines():
        parts = line.split()
        if parts:
            rows.append((parts[0], parts[1] if len(parts) > 1 else "PENDING"))
    return rows


def resize(cfg, n: int) -> None:
    gcloud(["compute", "instance-groups", "managed", "resize", MIG, f"--zone={cfg['ZONE']}", f"--size={n}"], cfg)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="don't ask before creating the VM")
    ap.add_argument("--timeout", type=float, default=900)
    ap.add_argument("--worker-kind", choices=["stub", "real"], default=None,
                    help="default: 'stub' if WORKER_IMAGE contains 'stub', else 'real'")
    a = ap.parse_args()
    cfg = load_env()
    image = cfg.get("WORKER_IMAGE", "")
    kind = a.worker_kind or ("stub" if "stub" in image else "real")
    out = (INFRA / "results" / "boot_time_stub.csv") if kind == "stub" else (REPO / "bench" / "results" / "boot_time.csv")

    pid = INFRA / ".run" / "autoscaler.pid"
    if pid.exists():
        try:
            os.kill(int(pid.read_text().strip()), 0)
            sys.exit("the autoscaler is running and would fight this resize: stop it first (kill $(cat infra/.run/autoscaler.pid))")
        except (OSError, ValueError):
            pass

    r = get_redis(cfg)
    r.ping()
    size = gcloud(["compute", "instance-groups", "managed", "describe", MIG, f"--zone={cfg['ZONE']}",
                   "--format=value(targetSize)"], cfg).stdout.strip()
    if size != "0" or mig_instances(cfg):
        sys.exit(f"{MIG} must be at size 0 with no VMs first (target size now {size}); run: infra/gcp/public_pool.sh resize 0")
    before = {h["worker_id"] for h in heartbeats(r) if h.get("pool") == "public"}

    print(f"Boot test: 1 x {cfg['PUBLIC_MACHINE']} Spot VM in {cfg['ZONE']}, image {image} (worker_kind={kind}).")
    print(f"Rough cost: a few minutes at ~${cfg.get('EST_PUBLIC_USD_PER_HOUR', '0.08')}/hour (estimate). Row goes to {out.relative_to(REPO)}")
    if not a.yes and input("Create the VM? [y/N] ").strip().lower() not in ("y", "yes"):
        print("cancelled")
        return 1

    seconds = None
    try:
        t0 = time.monotonic()
        resize(cfg, 1)
        st = Status(a.timeout, "boot: ")
        name, vm_state, last_list = None, "requested", 0.0
        while st.elapsed() < a.timeout:
            now = time.monotonic()
            if now - last_list > 6:  # gcloud is slow: ask about the VM every ~6 s, Redis every 1 s
                inst = mig_instances(cfg)
                if inst:
                    name, vm_state = inst[0]
                last_list = now
            hit = None
            for h in heartbeats(r):
                wid = str(h.get("worker_id"))
                if h.get("pool") == "public" and wid not in before and (name is None or name in wid):
                    hit = h
                    break
            if hit:
                seconds = round(time.monotonic() - t0, 1)
                st.done(f"READY: worker {hit['worker_id']} heartbeat after {seconds} s")
                break
            st.update(f"VM {name or '(not named yet)'} {vm_state}; waiting for its worker heartbeat")
            time.sleep(1)
        else:
            st.done("TIMEOUT: no heartbeat (check: gcloud compute instances get-serial-port-output <vm> | grep vc-startup)")
    finally:
        print("resizing vc-public back to 0 ...")
        resize(cfg, 0)
        st2 = Status(300, "scale-down: ")
        while st2.elapsed() < 300:
            left = mig_instances(cfg)
            if not left:
                st2.done("vc-public is empty (0 VMs)")
                break
            st2.update(", ".join(f"{n} {s}" for n, s in left))
            time.sleep(4)
        else:
            st2.done("WARNING: VMs still listed; run infra/teardown.sh")

    if seconds is None:
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    new = not out.exists()
    with out.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(COLUMNS)
        w.writerow([dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), cfg["REGION"],
                    cfg["PUBLIC_MACHINE"], image, kind, seconds])
    print(f"row appended to {out.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
