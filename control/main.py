import base64, os, threading
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlmodel import Session, select
from control.config import CFG
from control.db import engine, init_db, Job, Task, Event, new_id, log_event
from control import infra, scheduler, crypto, graph, leases, metering, ui_api, public_guard

app = FastAPI(title="Verifiable Cloud control plane")

# Lock for requests through a public tunnel (control/public_guard.py): only the console's routes, only with
# x-vc-token = VC_PUBLIC_TOKEN. Added before CORS, so CORS is the outer layer and refusals carry CORS headers.
_public_token = os.environ.get("VC_PUBLIC_TOKEN", "").strip()

@app.middleware("http")
async def tunnel_lock(request: Request, call_next):
    refused = public_guard.decide(request.method, request.url.path, request.headers, _public_token)
    if refused:
        return JSONResponse({"detail": refused[1]}, status_code=refused[0])
    return await call_next(request)

# Optional CORS, for the console served from another origin (e.g. a Vercel link with ?api=<this API>).
# VC_CORS_ORIGINS = comma-separated origins, e.g. "https://vc-console.vercel.app,http://localhost:5500".
# Empty or unset (the default): no CORS middleware at all, so behaviour is unchanged.
def cors_origins(value: Optional[str]) -> list:
    return [o.strip().rstrip("/") for o in (value or "").split(",") if o.strip()]

if _origins := cors_origins(os.environ.get("VC_CORS_ORIGINS")):
    app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_methods=["*"], allow_headers=["*"])

app.include_router(ui_api.router)       # demo console API (/api/...)
app.mount("/ui", StaticFiles(directory=Path(__file__).parent / "ui", html=True), name="ui")

@app.get("/", include_in_schema=False)
def home():
    return RedirectResponse("/ui/")

class JobIn(BaseModel):                 # contract 1
    program: str
    input_b64: str
    sensitivity: str
    segment_po2: int = 19

class TaskResult(BaseModel):            # contract 3
    task_id: str
    status: str
    worker_id: str
    pool: str
    started_at: float
    ended_at: float
    output_key: Optional[str] = None
    segments: Optional[int] = None
    cycles: Optional[int] = None
    error: Optional[str] = None
    dev_mode: Optional[bool] = None     # contracts addition 9: true = RISC0_DEV_MODE, the proof is FAKE

class EventIn(BaseModel):               # Part 3's autoscaler posts here
    kind: str                           # e.g. "scaling"
    message: str
    data: dict = {}
    ts: Optional[float] = None          # when it happened (Unix s); default: data.decided_at, else receive time

class CancelIn(BaseModel):
    reason: str = "cancelled by user"

@app.on_event("startup")
def startup():
    init_db(); infra.ensure_bucket()
    threading.Thread(target=leases.watchdog_loop, daemon=True).start()

@app.post("/jobs")
def submit(j: JobIn):
    if j.sensitivity not in ("high", "medium", "low"):
        raise HTTPException(400, "sensitivity must be high, medium or low")
    raw = base64.b64decode(j.input_b64)
    pool, reason = scheduler.place(j.sensitivity, infra.cluster_state(), CFG["mode"])
    job = Job(id=new_id("j"), program=j.program, sensitivity=j.sensitivity, pool=pool, segment_po2=j.segment_po2)
    jid = job.id
    # A key for every secret job, and for any job outside the public pool: vc-worker refuses an
    # execute/prove task on private or confidential that has no key (e.g. a low job upgraded by
    # place(), or any job in all_private mode).
    key = crypto.new_job_key(jid) if j.sensitivity in ("high", "medium") or pool != "public" else None
    infra.put(graph.input_key(job), crypto.encrypt(key, raw) if key else raw)
    with Session(engine) as s:
        s.add(job)
        log_event(s, "placement", f"job {jid} ({j.sensitivity}) -> {pool}: {reason}",
                  job_id=jid, sensitivity=j.sensitivity, pool=pool, mode=CFG["mode"])
        graph.start_job(s, job)
    return {"job_id": jid, "pool": pool}

@app.get("/jobs/{job_id}")
def job_status(job_id: str):
    with Session(engine) as s:
        job = s.get(Job, job_id)
        if not job:
            raise HTTPException(404, "no such job")
        tasks = s.exec(select(Task).where(Task.job_id == job_id)).all()
        return {**job.model_dump(), "tasks": {st: sum(t.status == st for t in tasks) for st in ("queued", "running", "done", "failed", "cancelled")}}

@app.get("/jobs/{job_id}/receipt")
def receipt(job_id: str):
    with Session(engine) as s:
        job = s.get(Job, job_id)
    if not job or job.status != "done":
        raise HTTPException(409, "job not finished")
    return {"receipt_b64": base64.b64encode(infra.get(job.receipt_key)).decode(),
            "journal_b64": base64.b64encode(infra.get(job.journal_key)).decode()}

@app.post("/jobs/{job_id}/cancel")
def cancel(job_id: str, body: Optional[CancelIn] = None):
    """Drop the job's queued tasks, mark it cancelled, erase its key and objects. A job that already
    ended is left as it is ("changed": false)."""
    out = graph.cancel_job(job_id, (body or CancelIn()).reason)
    if out is None:
        raise HTTPException(404, "no such job")
    return out

@app.post("/tasks/{task_id}/done")
def task_done(task_id: str, res: TaskResult):
    graph.on_task_done(res)
    return {"ok": True}

@app.get("/workers")
def workers(): return infra.live_workers()

@app.get("/metrics")
def metrics():
    with Session(engine) as s:
        jobs = s.exec(select(Job)).all()
    return {"queues": {p: v["queue"] for p, v in infra.cluster_state().items()},
            "jobs": {st: sum(j.status == st for j in jobs) for st in ("queued", "running", "done", "failed", "cancelled")}}

@app.get("/jobs/{job_id}/cost")
def cost(job_id: str):
    with Session(engine) as s:
        return metering.job_cost(s, job_id)

@app.post("/events")
def add_event(e: EventIn):
    data = dict(e.data)
    if "ts" in data:                    # keep a data field named ts; it must not clash with the column
        data["data_ts"] = data.pop("ts")
    ts = e.ts
    if ts is None and isinstance(data.get("decided_at"), (int, float)):
        ts = float(data["decided_at"])  # the autoscaler's decision time (INTEGRATION_ISSUES #12)
    with Session(engine) as s:
        log_event(s, e.kind, e.message, ts=ts, **data); s.commit()
    return {"ok": True}

@app.post("/admin/mode/{mode}")         # used by the E3 experiment
def set_mode(mode: str):
    if mode not in ("hybrid", "all_public", "all_private"): raise HTTPException(400)
    CFG["mode"] = mode
    return {"mode": mode}
