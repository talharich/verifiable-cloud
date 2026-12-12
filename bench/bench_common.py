"""Shared helpers for the Part 3 benchmarks (E1 scaling, E4 burst).

Real jobs only: they go through the control API (POST /jobs, plan section 2.1) and are polled
until done. If the API is down the scripts stop before writing anything. Rows are tagged with
date, region, machine_type and worker_kind; stub runs are refused (they'd be fake results).
"""
from __future__ import annotations

import base64
import csv
import datetime as dt
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "infra"))
from vc_common import POOLS, Status, get_redis, heartbeats, load_env, queue_depths  # noqa: E402

RESULTS = REPO / "bench" / "results"
CFG = load_env()
API = CFG.get("CONTROL_API", "http://127.0.0.1:8000").rstrip("/")
DONE = {"done", "ok", "finished", "succeeded", "success"}
FAILED = {"failed", "error", "cancelled"}


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def require_api(http) -> None:
    try:
        http.get(f"{API}/docs", timeout=5)
    except Exception as e:
        sys.exit(f"STOP: control API not reachable at {API} ({type(e).__name__}).\n"
                 "These benchmarks need the live pipeline: Eisha's control API + real workers. Nothing was written.")


def hashloop_input(loops: int) -> str:
    """hash_loop's input is one u32 (little-endian): the loop count (worker/README.md)."""
    return base64.b64encode(loops.to_bytes(4, "little")).decode()


def submit(http, program: str, input_b64: str, sensitivity: str, po2: int) -> str:
    r = http.post(f"{API}/jobs", json={"program": program, "input_b64": input_b64,
                                       "sensitivity": sensitivity, "segment_po2": po2}, timeout=30)
    r.raise_for_status()
    body = r.json()
    jid = body.get("job_id") or body.get("id")
    if not jid:
        sys.exit(f"STOP: POST /jobs answered without a job id: {body}")
    return str(jid)


def job(http, jid: str) -> dict:
    r = http.get(f"{API}/jobs/{jid}", timeout=15)
    r.raise_for_status()
    return r.json()


def job_cost(http, jid: str) -> dict:
    try:
        r = http.get(f"{API}/jobs/{jid}/cost", timeout=15)
        return r.json() if r.status_code == 200 else {}
    except Exception:
        return {}


def status_of(j: dict) -> str:
    return str(j.get("status", "")).lower()


def first(d: dict, *keys):
    for k in keys:
        if d.get(k) is not None:
            return d[k]
    return None


def worker_kind(pool: str) -> str:
    """'stub' if any live worker in the pool is a stub, 'real' if all are real, '' if none."""
    hbs = [h for h in heartbeats(get_redis(CFG)) if h.get("pool") == pool]
    if not hbs:
        return ""
    return "stub" if any(str(h.get("worker_id", "")).startswith("stub-") for h in hbs) else "real"


def refuse_stub(pool: str) -> None:
    if worker_kind(pool) == "stub" or "stub" in CFG.get("WORKER_IMAGE", ""):
        sys.exit("STOP: stub workers (or a stub WORKER_IMAGE) are in use. Benchmarks only record real workers; "
                 "switch WORKER_IMAGE to the real vc-worker image.")


def autoscaler_running() -> bool:
    pid = REPO / "infra" / ".run" / "autoscaler.pid"
    if not pid.exists():
        return False
    try:
        import os

        os.kill(int(pid.read_text().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def resize_public(n: int) -> None:
    subprocess.run([str(REPO / "infra" / "gcp" / "public_pool.sh"), "resize", str(n)], check=True,
                   env={**__import__("os").environ, "ASSUME_YES": "1"})


def mig_target() -> int | None:
    p = subprocess.run(["gcloud", "compute", "instance-groups", "managed", "describe", "vc-public",
                        f"--zone={CFG['ZONE']}", f"--project={CFG['PROJECT_ID']}", "--format=value(targetSize)"],
                       capture_output=True, text=True)
    return int(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip().isdigit() else None


def append_rows(path: Path, columns: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def wait_jobs(http, jids: list[str], timeout_s: float, label: str, on_tick=None) -> dict[str, dict]:
    """Poll until every job is done/failed. Live status line. Returns {job_id: final job dict}."""
    st = Status(timeout_s, label)
    final: dict[str, dict] = {}
    while st.elapsed() < timeout_s:
        for jid in jids:
            if jid in final:
                continue
            try:
                j = job(http, jid)
            except Exception:
                continue
            if status_of(j) in DONE | FAILED:
                j["_wall_done"] = time.time()
                final[jid] = j
        if on_tick:
            on_tick(final)
        if len(final) == len(jids):
            st.done(f"{label}all {len(jids)} job(s) finished")
            return final
        st.update(f"{len(final)}/{len(jids)} done")
        time.sleep(2)
    st.done(f"{label}TIMEOUT with {len(final)}/{len(jids)} done")
    return final


def queue_depths_safe(r) -> dict[str, int | None]:
    try:
        return queue_depths(r)
    except Exception:
        return {p: None for p in POOLS}


# ---------------------------------------------------------------- Part 2 API extras

def set_mode(http, mode: str) -> None:
    """POST /admin/mode/{mode} (Eisha's control plane): hybrid | all_public | all_private."""
    r = http.post(f"{API}/admin/mode/{mode}", timeout=10)
    r.raise_for_status()
    print(f"scheduler mode -> {mode}")


def verify_receipt(http, jid: str, program: str) -> tuple[bool, str]:
    """Fetch the job's final receipt and check it with vc-verify, dev mode OFF.
    A dev-mode (fake) receipt is INVALID here, so no fake proof can produce a bench row."""
    import base64
    import os
    import tempfile

    sys.path.insert(0, str(REPO / "dashboard"))
    import data as dash  # vc-verify path + programs.json the worker image was built with

    vc = dash.vc_verify_path()
    if not vc:
        return False, "vc-verify not available (infra/extract_verifier.sh)"
    r = http.get(f"{API}/jobs/{jid}/receipt", timeout=30)
    if r.status_code != 200:
        return False, f"no receipt (HTTP {r.status_code})"
    with tempfile.NamedTemporaryFile(suffix=".receipt", delete=False) as f:
        f.write(base64.b64decode(r.json()["receipt_b64"]))
    env = {k: v for k, v in os.environ.items() if k != "RISC0_DEV_MODE"}
    try:
        p = subprocess.run([str(vc), f.name, "--program", program, "--programs", str(dash.programs_json()), "--json"],
                           capture_output=True, text=True, timeout=120, env=env)
    finally:
        os.unlink(f.name)
    import json as _json

    try:
        out = _json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return False, (p.stderr or "vc-verify gave no output").strip()[-200:]
    return bool(out.get("valid")), out.get("receipt_kind") or out.get("error", "")
