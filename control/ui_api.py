"""Read-mostly API for the demo console (control/ui, served at /ui/). Everything here comes from the
same SQLite tables and Redis keys the workers and the dashboard use; nothing is simulated.

  GET  /api/overview          mode, rates, pools (queue / workers / busy), job counts, secrets exposed
  GET  /api/jobs              recent jobs (or ?ids=a,b) with progress, time, cost, requeues
  GET  /api/jobs/{id}/tasks   the job's task graph: execute -> prove -> join tree -> finalize
  GET  /api/events            event log after an id (placement, task, lease, job, cancel, scaling)
  GET  /api/economics         metered cost of finished jobs since a time, and what it would cost elsewhere
  POST /api/demo/submit       build a guest input (control/demo_inputs.py) and submit 1..200 jobs
  POST /api/demo/bank         send an agent's transfer + its job's receipt to DemoBank (contract 5)
"""
import base64, json, time
import httpx
from typing import Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select, col
from control.config import CFG
from control.db import engine, Job, Task, Event
from control import infra, demo_inputs

router = APIRouter(prefix="/api")
STATUSES = ("queued", "running", "done", "failed", "cancelled")

@router.get("/overview")
def overview():
    workers = infra.live_workers()
    pools = {}
    for p in infra.POOLS:
        mine = [w for w in workers if w.get("pool") == p]
        pools[p] = {"queue": infra.r.llen(f"q:{p}"), "workers": len(mine),
                    "busy": sum(w.get("state") == "busy" for w in mine),
                    "rate_usd_per_hour": CFG["rates_usd_per_hour"][p]}
    with Session(engine) as s:
        jobs = s.exec(select(Job.status, Job.sensitivity, Job.pool, Job.dev_mode)).all()
    return {
        "now": time.time(), "mode": CFG["mode"], "pools": pools,
        "workers": sorted(workers, key=lambda w: (w.get("pool", ""), w.get("worker_id", ""))),
        "jobs": {st: sum(j[0] == st for j in jobs) for st in STATUSES},
        # E3's measure: secret (high/medium) jobs whose input went to a Spot VM nobody vouches for
        "secrets_exposed": sum(j[1] in ("high", "medium") and j[2] == "public" for j in jobs),
        "dev_mode_jobs": sum(bool(j[3]) for j in jobs),
        "programs": demo_inputs.available(),
        "max_attempts": CFG["max_attempts"],
    }

def _job_rows(jobs, s):
    ids = [j.id for j in jobs]
    tasks = s.exec(select(Task).where(col(Task.job_id).in_(ids))).all() if ids else []
    by_job = {}
    for t in tasks:
        by_job.setdefault(t.job_id, []).append(t)
    out = []
    for j in jobs:
        ts = by_job.get(j.id, [])
        done = [t for t in ts if t.status == "done"]
        out.append({
            "id": j.id, "program": j.program, "sensitivity": j.sensitivity, "pool": j.pool,
            "status": j.status, "segments": j.n_segments,
            "proven": sum(t.kind == "prove" and t.status == "done" for t in ts),
            "tasks_done": len(done), "tasks_total": len(ts),
            "created_at": j.created_at, "finished_at": j.finished_at,
            "seconds": round((j.finished_at or time.time()) - j.created_at, 1),
            "worker_seconds": round(sum(t.ended_at - t.started_at for t in done), 2),
            "cost_usd": round(sum(t.cost_usd or 0 for t in done), 6),
            "requeues": sum(t.attempt - 1 for t in ts),
            "dev_mode": j.dev_mode, "error": j.error,
            "running_on": sorted({t.worker_id for t in ts if t.status == "running" and t.worker_id}),
        })
    return out

@router.get("/jobs")
def jobs(limit: int = 50, ids: Optional[str] = None):
    with Session(engine) as s:
        q = select(Job)
        if ids:
            q = q.where(col(Job.id).in_([i for i in ids.split(",") if i][:500]))
        else:
            q = q.order_by(col(Job.created_at).desc()).limit(max(1, min(limit, 500)))
        return _job_rows(s.exec(q).all(), s)

@router.get("/jobs/{job_id}/tasks")
def job_tasks(job_id: str):
    with Session(engine) as s:
        if not s.get(Job, job_id):
            raise HTTPException(404, "no such job")
        ts = s.exec(select(Task).where(Task.job_id == job_id).order_by(col(Task.queued_at))).all()
    order = {"execute": 0, "prove": 1, "join": 2, "finalize": 3}
    rows = [{"id": t.id, "kind": t.kind, "lo": t.lo, "hi": t.hi, "status": t.status, "attempt": t.attempt,
             "worker_id": t.worker_id, "pool": t.pool, "dev_mode": t.dev_mode,
             "seconds": round(t.ended_at - t.started_at, 2) if t.started_at and t.ended_at else None,
             "cost_usd": t.cost_usd} for t in ts]
    return sorted(rows, key=lambda r: (order.get(r["kind"], 9), (r["hi"] or 0) - (r["lo"] or 0), r["lo"] or 0))

@router.get("/events")
def events(after: int = 0, limit: int = 100, kind: Optional[str] = None):
    with Session(engine) as s:
        q = select(Event).where(Event.id > after)
        if kind:
            q = q.where(Event.kind == kind)
        rows = s.exec(q.order_by(col(Event.id).desc()).limit(max(1, min(limit, 500)))).all()
    return [{"id": e.id, "ts": e.ts, "kind": e.kind, "job_id": e.job_id, "message": e.message,
             "data": json.loads(e.data or "{}")} for e in reversed(rows)]

@router.get("/economics")
def economics(since: float = 0):
    """Finished jobs since `since`: what they cost (busy worker time x the pool's all-in rate) and what
    the same worker time would cost if every task ran in one pool. Idle VM time is not in here: the
    autoscaler keeps it short, and it shows in the GCP bill, not in per-job metering."""
    rates = CFG["rates_usd_per_hour"]
    with Session(engine) as s:
        jobs = s.exec(select(Job).where(Job.status == "done", Job.created_at >= since)).all()
        ids = [j.id for j in jobs]
        tasks = s.exec(select(Task).where(col(Task.job_id).in_(ids), Task.status == "done")).all() if ids else []
    secs = {p: 0.0 for p in rates}
    cost = {p: 0.0 for p in rates}
    for t in tasks:
        secs[t.pool] += t.ended_at - t.started_at
        cost[t.pool] += t.cost_usd or 0
    total_s, total = sum(secs.values()), sum(cost.values())
    by_sens = {}
    job_cost = {}
    for t in tasks:
        job_cost[t.job_id] = job_cost.get(t.job_id, 0) + (t.cost_usd or 0)
    for j in jobs:
        b = by_sens.setdefault(j.sensitivity, {"jobs": 0, "cost_usd": 0.0, "seconds": 0.0, "segments": 0})
        b["jobs"] += 1; b["cost_usd"] += job_cost.get(j.id, 0); b["seconds"] += j.finished_at - j.created_at
        b["segments"] += j.n_segments or 0
    return {
        "since": since, "jobs": len(jobs), "segments": sum(j.n_segments or 0 for j in jobs),
        "worker_seconds": {p: round(v, 2) for p, v in secs.items()},
        "cost_usd": {p: round(v, 6) for p, v in cost.items()}, "total_usd": round(total, 6),
        "if_all_in": {p: round(total_s * r / 3600, 6) for p, r in rates.items()},
        "by_sensitivity": {k: {"jobs": v["jobs"], "segments": v["segments"],
                               "cost_per_job_usd": round(v["cost_usd"] / v["jobs"], 6),
                               "mean_seconds": round(v["seconds"] / v["jobs"], 1)} for k, v in by_sens.items()},
        "rates_usd_per_hour": rates, "usd_to_pkr": CFG["usd_to_pkr"],
        "dev_mode_jobs": sum(bool(j.dev_mode) for j in jobs),
    }

class Transfer(BaseModel):
    to: str = "ACC-2042"
    amount_pkr: int = 5000
    memo: str = "rent"

class DemoSubmit(BaseModel):
    program: str = "hash_loop"
    sensitivity: str = "low"
    count: int = 1
    loops: int = 100                    # hash_loop
    transfer: Optional[Transfer] = None # agent_safety_check
    rows: Optional[int] = None          # fraud_check: first n transactions (default all 498)
    input_b64: Optional[str] = None     # any program: send these bytes as they are

@router.post("/demo/submit")
def demo_submit(d: DemoSubmit):
    from control.main import JobIn, submit  # here, not at import time: main imports this module
    if not 1 <= d.count <= 200:
        raise HTTPException(400, "count must be 1..200")
    if d.input_b64 is None and not demo_inputs.available().get(d.program):
        raise HTTPException(400, f"can't build an input for {d.program} here (guests/ not found); upload one")
    out = []
    try:
        for _ in range(d.count):
            if d.input_b64 is not None:
                raw = base64.b64decode(d.input_b64)
            elif d.program == "hash_loop":
                raw = demo_inputs.hash_loop(d.loops)
            elif d.program == "agent_safety_check":
                t = d.transfer or Transfer()
                action = demo_inputs.safety_action(t.to, t.amount_pkr, t.memo)
                raw = demo_inputs.agent_safety_check(action)
            else:
                raw = demo_inputs.fraud_check(d.rows)
            job = submit(JobIn(program=d.program, sensitivity=d.sensitivity, input_b64=base64.b64encode(raw).decode()))
            if d.program == "agent_safety_check" and d.input_b64 is None:
                # the action is the agent's secret input: it goes back to the caller (the agent) only,
                # never into SQLite; the caller needs it to ask DemoBank for the transfer
                job["action"] = action
            out.append(job)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"jobs": out}


class BankTransfer(BaseModel):
    job_id: str
    action: dict

@router.post("/demo/bank")
def demo_bank(b: BankTransfer):
    """Contract 5 on the agent's behalf: POST {action, receipt_b64} to DemoBank. A job that is not done
    has no receipt (an unsafe action makes the guest refuse, so no receipt can ever exist): the request
    then goes without one, and the bank refuses it. Returns the bank's status code and answer."""
    with Session(engine) as s:
        job = s.get(Job, b.job_id)
    if job is None:
        raise HTTPException(404, "no such job")
    body = {"action": b.action}
    if job.status == "done" and job.receipt_key:
        body["receipt_b64"] = base64.b64encode(infra.get(job.receipt_key)).decode()
    url = CFG.get("bank_url", "http://localhost:8100").rstrip("/") + "/transfer"
    try:
        r = httpx.post(url, json=body, timeout=30)
    except httpx.HTTPError as e:
        raise HTTPException(502, f"DemoBank not reachable at {url} ({type(e).__name__}); start demo/bank")
    try:
        answer = r.json()
    except ValueError:
        answer = {"detail": r.text[:300]}
    return {"bank_status": r.status_code, "sent_receipt": "receipt_b64" in body, "answer": answer,
            "job_status": job.status, "dev_mode": job.dev_mode}
