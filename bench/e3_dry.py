"""E3: 10 jobs (2 high, 3 medium, 5 low) under all_public, all_private, hybrid; 3 runs each.

Usage: python bench/e3_dry.py [--workers fake|dev|real] [--runs 3] [--out infra/results/e3_dry.csv]

Inputs are real guest inputs from bench/inputs/<program>.bin (made by bench/make_inputs.py), so the
same script drives fake workers, vc-worker in dev mode, and real proving. A program missing from
guests/programs.json (fraud_check, until Part 1 adds it) is replaced by hash_loop, and the CSV says so.
"""
import argparse, base64, csv, json, os, sys, time
import httpx
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # repo root, for `control`
from control.config import CFG

ap = argparse.ArgumentParser()
ap.add_argument("--workers", default="fake", help="label written to the CSV: fake | dev | real")
ap.add_argument("--runs", type=int, default=3)
ap.add_argument("--out", default="infra/results/e3_dry.csv")   # fake/dev workers: never bench/results/ (real proofs only)
a = ap.parse_args()

API = CFG["api_url"]
WANTED = [("agent_safety_check", "high")] * 2 + [("fraud_check", "medium")] * 3 + [("hash_loop", "low")] * 5
TRUSTED = {"high": {"private"}, "medium": {"private", "confidential"}, "low": {"private", "confidential", "public"}}

known = {p["name"] for p in json.load(open("guests/programs.json"))}
MIX = [(p if p in known else "hash_loop", s) for p, s in WANTED]
substituted = sorted({p for p, _ in WANTED if p not in known})
if substituted:
    print(f"WARNING: {substituted} not in programs.json; those jobs run hash_loop instead")

def load_input(program):
    path = f"bench/inputs/{program}.bin"
    if os.path.exists(path):
        return open(path, "rb").read()
    if program == "hash_loop":                       # u32 loop count, little-endian (guests/hashloop)
        return (100).to_bytes(4, "little")
    raise SystemExit(f"missing {path}: run bench/make_inputs.py first")

INPUTS = {p: base64.b64encode(load_input(p)).decode() for p in {p for p, _ in MIX}}

rows = []
for mode in ("all_public", "all_private", "hybrid"):
    for run in range(1, a.runs + 1):
        httpx.post(f"{API}/admin/mode/{mode}")
        t0 = time.time()
        jobs = [httpx.post(f"{API}/jobs", json={"program": p, "sensitivity": s, "input_b64": INPUTS[p]}).json()
                for p, s in MIX]
        while True:
            states = [httpx.get(f"{API}/jobs/{j['job_id']}").json()["status"] for j in jobs]
            if all(st in ("done", "failed", "cancelled") for st in states):
                break
            time.sleep(2)
        costs = [httpx.get(f"{API}/jobs/{j['job_id']}/cost").json() for j in jobs]
        rows.append({"mode": mode, "run": run, "workers": a.workers,
                     "jobs_done": states.count("done"), "jobs_failed": states.count("failed"),
                     "total_time_s": round(time.time() - t0, 1),
                     "total_cost_usd": round(sum(c["cost_usd"] for c in costs), 6),
                     "secrets_seen_by_untrusted": sum(j["pool"] not in TRUSTED[s] for (p, s), j in zip(MIX, jobs)),
                     "substituted": ";".join(substituted)})
        print(rows[-1])
httpx.post(f"{API}/admin/mode/hybrid")
os.makedirs(os.path.dirname(a.out), exist_ok=True)
with open(a.out, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)
