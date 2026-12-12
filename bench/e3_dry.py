"""E3: 10 jobs (2 high, 3 medium, 5 low) under all_public, all_private, hybrid; 3 runs each."""
import base64, csv, os, time
import httpx
from control.config import CFG

API = CFG["api_url"]
MIX = [("agent_safety_check", "high")] * 2 + [("fraud_check", "medium")] * 3 + [("hash_loop", "low")] * 5
TRUSTED = {"high": {"private"}, "medium": {"private", "confidential"}, "low": {"private", "confidential", "public"}}

rows = []
for mode in ("all_public", "all_private", "hybrid"):
    for run in (1, 2, 3):
        httpx.post(f"{API}/admin/mode/{mode}")
        t0 = time.time()
        jobs = [httpx.post(f"{API}/jobs", json={"program": p, "sensitivity": s,
                "input_b64": base64.b64encode(os.urandom(64)).decode()}).json() for p, s in MIX]
        while any(httpx.get(f"{API}/jobs/{j['job_id']}").json()["status"] not in ("done", "failed") for j in jobs):
            time.sleep(1)
        costs = [httpx.get(f"{API}/jobs/{j['job_id']}/cost").json() for j in jobs]
        rows.append({"mode": mode, "run": run, "workers": "fake",
                     "total_time_s": round(time.time() - t0, 1),
                     "total_cost_usd": round(sum(c["cost_usd"] for c in costs), 6),
                     "secrets_seen_by_untrusted": sum(j["pool"] not in TRUSTED[s] for (p, s), j in zip(MIX, jobs))})
        print(rows[-1])
httpx.post(f"{API}/admin/mode/hybrid")
os.makedirs("bench/results", exist_ok=True)
with open("bench/results/e3_dry.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)
