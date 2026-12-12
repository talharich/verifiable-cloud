import json, threading, time
from sqlmodel import Session, select, col
from control.config import CFG
from control.db import engine, Job, Task, new_id, log_event
from control import infra, crypto, metering

LOCK = threading.Lock()                 # one callback at a time, so a join is never pushed twice

def input_key(j): return f"jobs/{j}/input.bin"
def seg_key(j, i): return f"jobs/{j}/seg/{i}.bin"
def rcpt_key(j, lo, hi): return f"jobs/{j}/rcpt/{lo}.bin" if lo == hi else f"jobs/{j}/rcpt/{lo}-{hi}.bin"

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
    push_task(s, job, "execute", input_key=input_key(job.id), output_key=f"jobs/{job.id}/journal.bin",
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
        log_event(s, "job", f"job {job.id} failed after {t.attempt} attempts: {reason}", job_id=job.id, task_id=t.id)
        crypto.delete_job_key(job.id)
        infra.delete_prefix(f"jobs/{job.id}/")
        s.commit(); return
    t.attempt += 1
    t.status, t.worker_id, t.started_at, t.lease_deadline, t.queued_at = "queued", None, None, None, time.time()
    log_event(s, "lease", f"requeued {t.kind} {t.id} (attempt {t.attempt}): {reason}", job_id=job.id, task_id=t.id)
    s.commit()
    infra.push(t.pool, with_key(json.loads(t.message)))

def on_task_done(res):
    with LOCK, Session(engine) as s:
        t = s.get(Task, res.task_id)
        if t is None or t.status in ("done", "failed"):
            return                      # late duplicate from a worker whose task was requeued
        job = s.get(Job, t.job_id)
        if res.status != "ok":
            return retry_or_fail(s, t, job, res.error or "worker error")
        t.status, t.worker_id, t.started_at, t.ended_at = "done", res.worker_id, res.started_at, res.ended_at
        t.cost_usd = metering.task_cost(t)
        log_event(s, "task", f"{t.kind} {t.id} done on {res.worker_id} in {res.ended_at - res.started_at:.1f}s",
                  job_id=job.id, task_id=t.id, pool=t.pool)

        if t.kind == "execute":
            job.status, job.n_segments, job.cycles, job.journal_key = "running", res.segments, res.cycles, t.output_key
            s.commit()
            for i in range(res.segments):
                push_task(s, job, "prove", i, i, segment_key=seg_key(job.id, i), output_key=rcpt_key(job.id, i, i))

        elif t.kind in ("prove", "join"):
            s.commit()
            up = parent(t.lo, t.hi, job.n_segments)
            if up is None:              # this receipt covers every segment
                # contracts addition 5: input_key = root receipt; the worker reads the journal
                # from jobs/<job>/journal.bin, where execute stored it
                push_task(s, job, "finalize", input_key=t.output_key, output_key=f"jobs/{job.id}/receipt.bin")
            else:
                (plo, phi), (slo, shi) = up
                sibling = s.exec(select(Task).where(Task.job_id == job.id, Task.lo == slo, Task.hi == shi,
                                 Task.status == "done", col(Task.kind).in_(("prove", "join")))).first()
                if sibling:
                    (llo, lhi), (rlo, rhi) = sorted([(t.lo, t.hi), (slo, shi)])
                    push_task(s, job, "join", plo, phi, left_key=rcpt_key(job.id, llo, lhi),
                              right_key=rcpt_key(job.id, rlo, rhi), output_key=rcpt_key(job.id, plo, phi))

        elif t.kind == "finalize":
            job.status, job.receipt_key, job.finished_at = "done", t.output_key, time.time()
            log_event(s, "job", f"job {job.id} done: {job.n_segments} segments", job_id=job.id)
            s.commit()
            crypto.delete_job_key(job.id)
            infra.delete_prefix(f"jobs/{job.id}/", keep=(job.receipt_key, job.journal_key))
