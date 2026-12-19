import json, threading, time
from sqlmodel import Session, select, col
from control.config import CFG
from control.db import engine, Job, Task, new_id, log_event
from control import infra, crypto, metering

LOCK = threading.Lock()                 # one callback at a time, so a join is never pushed twice

# Storage keys start with the job's pool: <pool>/jobs/<job_id>/... (contracts addition 12, integration
# issue 16), so a storage user can be limited to one pool's prefix. A job's tasks all run in job.pool.
# vc-worker builds the segment and journal keys itself from the task's pool and job_id, the same way.
def job_prefix(job):
    if job.pool not in infra.POOLS or not job.id.replace("_", "").replace("-", "").isalnum():
        raise ValueError(f"refusing to build storage keys from pool {job.pool!r}, job id {job.id!r}")
    return f"{job.pool}/jobs/{job.id}/"
def input_key(job): return f"{job_prefix(job)}input.bin"
def journal_key(job): return f"{job_prefix(job)}journal.bin"
def receipt_key(job): return f"{job_prefix(job)}receipt.bin"
def seg_key(job, i): return f"{job_prefix(job)}seg/{i}.bin"
def rcpt_key(job, lo, hi): return f"{job_prefix(job)}rcpt/{lo}.bin" if lo == hi else f"{job_prefix(job)}rcpt/{lo}-{hi}.bin"

def with_key(msg):                      # the key is added only to what goes into Redis
    k = crypto.key_b64(msg["job_id"])
    return {**msg, "enc_key_b64": k} if k else msg

def push_task(s, job, kind, lo=None, hi=None, **keys):
    t = Task(id=new_id("t"), job_id=job.id, kind=kind, pool=job.pool, lo=lo, hi=hi, message="")
    msg = {"task_id": t.id, "job_id": job.id, "kind": kind, "pool": job.pool, "program": job.program, **keys}
    t.message, t.output_key = json.dumps(msg), keys.get("output_key")   # saved WITHOUT the key
    s.add(t); s.commit()               # commit BEFORE pushing, so a fast worker finds the task
    infra.push(job.pool, with_key(msg))

def start_job(s, job):
    push_task(s, job, "execute", input_key=input_key(job), output_key=journal_key(job),
              segment_po2=job.segment_po2)

def children(lo, hi):
    mid = (lo + hi) // 2
    return (lo, mid), (mid + 1, hi)

def parent(lo, hi, n):
    """(parent range, sibling range) of (lo, hi) in the tree over 0..n-1; None for the root."""
    a, b = 0, n - 1
    if (lo, hi) == (a, b):
        return None
    while True:
        left, right = children(a, b)
        if (lo, hi) == left: return (a, b), right
        if (lo, hi) == right: return (a, b), left
        a, b = left if hi <= left[1] else right

def retry_or_fail(s, t, job, reason):   # also used by the lease watchdog (Step 8)
    if t.attempt >= CFG["max_attempts"]:
        t.status, job.status, job.error = "failed", "failed", f"{t.kind} {t.id}: {reason}"
        job.finished_at = time.time()
        log_event(s, "job", f"job {job.id} failed after {t.attempt} attempts: {reason}", job_id=job.id, task_id=t.id)
        # the job is over: its other open tasks must not run or be requeued by the watchdog
        infra.remove_queued(job.pool, job.id)
        for other in s.exec(select(Task).where(Task.job_id == job.id, Task.id != t.id,
                                               col(Task.status).in_(("queued", "running")))).all():
            other.status = "failed"
        crypto.delete_job_key(job.id)
        infra.delete_prefix(job_prefix(job))
        s.commit(); return
    t.attempt += 1
    t.status, t.worker_id, t.started_at, t.lease_deadline, t.queued_at = "queued", None, None, None, time.time()
    log_event(s, "lease", f"requeued {t.kind} {t.id} (attempt {t.attempt}): {reason}", job_id=job.id, task_id=t.id)
    s.commit()
    infra.push(t.pool, with_key(json.loads(t.message)))

def cancel_job(job_id, reason="cancelled by user"):
    """Stop a job: drop its queued tasks from Redis, mark the job and its open tasks cancelled,
    erase its key and its objects. A task already running on a worker finishes there; its result
    is then ignored and anything it wrote is deleted (see on_task_done).
    Returns None if there is no such job, else {"job_id", "status", "removed_from_queue", "changed"}."""
    with LOCK, Session(engine) as s:
        job = s.get(Job, job_id)
        if job is None:
            return None
        if job.status in ("done", "failed", "cancelled"):
            return {"job_id": job.id, "status": job.status, "removed_from_queue": 0, "changed": False}
        removed = infra.remove_queued(job.pool, job.id)
        open_tasks = s.exec(select(Task).where(Task.job_id == job.id, col(Task.status).in_(("queued", "running")))).all()
        for t in open_tasks:
            t.status, t.ended_at = "cancelled", t.ended_at or time.time()
        job.status, job.error, job.finished_at = "cancelled", reason, time.time()
        log_event(s, "cancel", f"job {job.id} cancelled: {reason} ({removed} queued task(s) removed, "
                  f"{sum(t.status == 'cancelled' for t in open_tasks)} open task(s) cancelled)", job_id=job.id)
        s.commit()
        crypto.delete_job_key(job.id)
        infra.delete_prefix(job_prefix(job))
        return {"job_id": job.id, "status": "cancelled", "removed_from_queue": removed, "changed": True}

def bad_report(t, res):
    """Why an "ok" result can't be used, or None. An execute must say how many segments to prove:
    a whole number from 1 to max_segments (a missing or absurd count would leave the job running with
    nothing queued, or flood the queue)."""
    if t.kind != "execute":
        return None
    n, cap = res.segments, CFG.get("max_segments", 4096)
    if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= cap:
        return f"bad execute report: segments={n!r} (need a whole number 1..{cap})"
    if res.cycles is not None and (not isinstance(res.cycles, int) or res.cycles < 0):
        return f"bad execute report: cycles={res.cycles!r}"
    return None

def on_task_done(res):
    with LOCK, Session(engine) as s:
        t = s.get(Task, res.task_id)
        if t is None or t.status in ("done", "failed"):
            return                      # late duplicate from a worker whose task was requeued
        job = s.get(Job, t.job_id)
        if t.status == "cancelled" or job.status in ("failed", "cancelled"):
            # the job ended while this task ran: ignore the result and delete what the worker wrote
            # after the job's objects were removed
            if t.status != "cancelled":
                t.status = job.status
            t.worker_id, t.ended_at = res.worker_id, res.ended_at
            s.commit()
            infra.delete_prefix(job_prefix(job))
            return
        if res.dev_mode is not None:    # contracts addition 9: a dev-mode (FAKE) proof marks the whole job
            t.dev_mode = res.dev_mode
            job.dev_mode = bool(job.dev_mode) or res.dev_mode
        if res.status != "ok":
            return retry_or_fail(s, t, job, res.error or "worker error")
        bad = bad_report(t, res)
        if bad:                         # issue 19: check before anything is marked done, so a bad
            return retry_or_fail(s, t, job, bad)    # report is retried / fails the job, never hangs it
        t.status, t.worker_id, t.started_at, t.ended_at = "done", res.worker_id, res.started_at, res.ended_at
        t.cost_usd = metering.task_cost(t)
        log_event(s, "task", f"{t.kind} {t.id} done on {res.worker_id} in {res.ended_at - res.started_at:.1f}s",
                  job_id=job.id, task_id=t.id, pool=t.pool)

        if t.kind == "execute":
            job.status, job.n_segments, job.cycles, job.journal_key = "running", res.segments, res.cycles, t.output_key
            s.commit()
            for i in range(res.segments):
                push_task(s, job, "prove", i, i, segment_key=seg_key(job, i), output_key=rcpt_key(job, i, i))

        elif t.kind in ("prove", "join"):
            s.commit()
            up = parent(t.lo, t.hi, job.n_segments)
            if up is None:              # this receipt covers every segment
                # contracts additions 5 + 12: input_key = root receipt; the worker reads the journal
                # from <pool>/jobs/<job>/journal.bin, where execute stored it
                push_task(s, job, "finalize", input_key=t.output_key, output_key=receipt_key(job))
            else:
                (plo, phi), (slo, shi) = up
                sibling = s.exec(select(Task).where(Task.job_id == job.id, Task.lo == slo, Task.hi == shi,
                                 Task.status == "done", col(Task.kind).in_(("prove", "join")))).first()
                if sibling:
                    (llo, lhi), (rlo, rhi) = sorted([(t.lo, t.hi), (slo, shi)])
                    push_task(s, job, "join", plo, phi, left_key=rcpt_key(job, llo, lhi),
                              right_key=rcpt_key(job, rlo, rhi), output_key=rcpt_key(job, plo, phi))

        elif t.kind == "finalize":
            job.status, job.receipt_key, job.finished_at = "done", t.output_key, time.time()
            log_event(s, "job", f"job {job.id} done: {job.n_segments} segments", job_id=job.id)
            s.commit()
            crypto.delete_job_key(job.id)
            infra.delete_prefix(job_prefix(job), keep=(job.receipt_key, job.journal_key))
