import time
from sqlmodel import Session, select, col
from control.config import CFG
from control.db import engine, Job, Task, Worker
from control import infra, graph

def check_once(now=None):
    now = now or time.time()
    workers = infra.live_workers()
    alive = {w["worker_id"] for w in workers}
    busy_with = {w["task_id"]: w["worker_id"] for w in workers if w.get("task_id")}
    with graph.LOCK, Session(engine) as s:
        for w in workers:               # keep the workers table current for the dashboard
            s.merge(Worker(id=w["worker_id"], pool=w["pool"], state=w["state"], task_id=w.get("task_id"), last_seen=now))
        tasks = s.exec(select(Task).where(col(Task.status).in_(("queued", "running")))).all()
        for t in tasks:
            lease = CFG["expected_seconds"][t.kind] * CFG["lease_multiplier"]
            if t.status == "queued" and t.id in busy_with:
                t.status, t.worker_id, t.started_at, t.lease_deadline = "running", busy_with[t.id], now, now + lease
            elif t.status == "running" and t.worker_id not in alive:
                graph.retry_or_fail(s, t, s.get(Job, t.job_id), f"heartbeat of {t.worker_id} expired")
            elif t.status == "running" and now > t.lease_deadline:
                graph.retry_or_fail(s, t, s.get(Job, t.job_id), f"no result within {lease:.0f}s lease")
        s.commit()

def watchdog_loop():
    while True:
        try:
            check_once()
        except Exception as e:          # never let the watchdog thread die
            print("watchdog error:", e)
        time.sleep(5)
