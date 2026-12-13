from sqlmodel import select
from control.config import CFG
from control.db import Job, Task

def task_cost(t):
    if t.started_at is None or t.ended_at is None:
        return 0.0
    return (t.ended_at - t.started_at) * CFG["rates_usd_per_hour"][t.pool] / 3600

def job_cost(s, job_id):
    job = s.get(Job, job_id)
    if not job:
        return {"error": "no such job"}
    tasks = s.exec(select(Task).where(Task.job_id == job_id, Task.status == "done")).all()
    by_pool, by_kind = {}, {}
    for t in tasks:
        by_pool[t.pool] = by_pool.get(t.pool, 0) + (t.cost_usd or 0)
        by_kind[t.kind] = by_kind.get(t.kind, 0) + (t.cost_usd or 0)
    total, fx = sum(by_pool.values()), CFG["usd_to_pkr"]
    return {"job_id": job.id, "status": job.status, "dev_mode": job.dev_mode,
            "sensitivity": job.sensitivity, "pool": job.pool,
            "segments": job.n_segments,
            "proof_time_s": round(job.finished_at - job.created_at, 2) if job.finished_at else None,
            "worker_seconds": round(sum(t.ended_at - t.started_at for t in tasks), 2),
            "cost_usd": round(total, 6), "cost_pkr": round(total * fx, 4),
            "by_pool_usd": by_pool, "by_kind_usd": by_kind}
