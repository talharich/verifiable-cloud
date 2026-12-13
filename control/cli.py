"""vc submit --program agent_safety_check --input action.json --sensitivity high [--wait]
   vc status <job> | vc cost <job> | vc receipt <job> | vc cancel <job> [--reason TEXT]"""
import argparse, base64, json, time
import httpx
from control.config import CFG

API = CFG["api_url"]
show = lambda d: print(json.dumps(d, indent=1))

def wait(job_id):
    t0 = time.time()
    while (st := httpx.get(f"{API}/jobs/{job_id}").json())["status"] not in ("done", "failed", "cancelled"):
        print(f"  {st['status']}  tasks {st['tasks']}", end="\r"); time.sleep(1)
    print(f"\n{job_id} {st['status']} after {time.time() - t0:.1f}s")

def main():
    ap = argparse.ArgumentParser(prog="vc")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("submit")
    p.add_argument("--program", required=True)
    p.add_argument("--input", required=True, help="file whose bytes are the secret input")
    p.add_argument("--sensitivity", required=True, choices=["high", "medium", "low"])
    p.add_argument("--segment-po2", type=int, default=19)
    p.add_argument("--wait", action="store_true")
    for name in ("status", "cost", "receipt"):
        sub.add_parser(name).add_argument("job")
    c = sub.add_parser("cancel")
    c.add_argument("job")
    c.add_argument("--reason", default="cancelled by user")
    a = ap.parse_args()
    if a.cmd == "submit":
        body = {"program": a.program, "sensitivity": a.sensitivity, "segment_po2": a.segment_po2,
                "input_b64": base64.b64encode(open(a.input, "rb").read()).decode()}
        r = httpx.post(f"{API}/jobs", json=body).json(); show(r)
        if a.wait: wait(r["job_id"])
    elif a.cmd == "status":
        show(httpx.get(f"{API}/jobs/{a.job}").json())
    elif a.cmd == "cost":
        show(httpx.get(f"{API}/jobs/{a.job}/cost").json())
    elif a.cmd == "cancel":
        show(httpx.post(f"{API}/jobs/{a.job}/cancel", json={"reason": a.reason}).json())
    else:
        r = httpx.get(f"{API}/jobs/{a.job}/receipt").json()
        open(f"{a.job}.receipt.bin", "wb").write(base64.b64decode(r["receipt_b64"]))
        print(f"saved {a.job}.receipt.bin")

if __name__ == "__main__":
    main()
