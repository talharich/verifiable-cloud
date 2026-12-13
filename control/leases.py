"""Lease watchdog: every 5 s, compare open tasks with the worker heartbeats in Redis and requeue
work whose worker is gone.

A running task is requeued when
  - its worker's heartbeat has expired (worker dead for 15 s),
  - its worker is alive but no longer names the task (the worker was restarted under the same id,
    or it moved on without its result reaching us), or
  - its lease (3x the expected time) has run out.
A queued task is requeued when it is in no Redis queue and no heartbeat names it: a worker popped it
and died before its first busy heartbeat (INTEGRATION_ISSUES #14).

The last two checks need the condition to hold for orphan_grace_s (default 20 s, longer than one
heartbeat expiry) across checks, so a worker that is between BLPOP and its busy heartbeat, or between
posting its result and going idle, is never mistaken for a lost one. If that still happens, the task
runs twice; tasks are idempotent and the first result wins."""
import time
from sqlmodel import Session, select, col
from control.config import CFG
from control.db import engine, Job, Task, Worker
from control import infra, graph

# task_id -> first time the task was seen without anyone holding it (in-memory; a restart of the
# control plane just starts the grace period again)
_unheld_since: dict[str, float] = {}

def _grace():
    return CFG.get("orphan_grace_s", 20)

def _unheld_for(task_id, now):
    """How long this task has been seen without a holder (0 on the first sighting)."""
    return now - _unheld_since.setdefault(task_id, now)

def check_once(now=None):
    now = now or time.time()
    workers = infra.live_workers()
    alive = {w["worker_id"]: w for w in workers}
    busy_with = {w["task_id"]: w["worker_id"] for w in workers if w.get("task_id")}
    in_queues = infra.queued_task_ids()            # read AFTER the heartbeats: a pop in between shows as busy next time
    with graph.LOCK, Session(engine) as s:
        for w in workers:               # keep the workers table current for the dashboard
            s.merge(Worker(id=w["worker_id"], pool=w["pool"], state=w["state"], task_id=w.get("task_id"), last_seen=now))
        tasks = s.exec(select(Task).where(col(Task.status).in_(("queued", "running")))).all()
        still_unheld = set()
        for t in tasks:
            lease = CFG["expected_seconds"][t.kind] * CFG["lease_multiplier"]
            if t.status == "queued":
                if t.id in busy_with:
                    t.status, t.worker_id, t.started_at, t.lease_deadline = "running", busy_with[t.id], now, now + lease
                elif t.id not in in_queues:
                    still_unheld.add(t.id)
                    if _unheld_for(t.id, now) >= _grace():
                        _unheld_since.pop(t.id, None)
                        graph.retry_or_fail(s, t, s.get(Job, t.job_id),
                                            "taken from the queue by a worker that died before its first heartbeat")
            elif t.worker_id not in alive:
                graph.retry_or_fail(s, t, s.get(Job, t.job_id), f"heartbeat of {t.worker_id} expired")
            elif alive[t.worker_id].get("task_id") != t.id:
                still_unheld.add(t.id)
                if _unheld_for(t.id, now) >= _grace():
                    _unheld_since.pop(t.id, None)
                    w = alive[t.worker_id]
                    graph.retry_or_fail(s, t, s.get(Job, t.job_id),
                                        f"{t.worker_id} is alive but no longer holds it "
                                        f"(now {w.get('state')}{', on ' + w['task_id'] if w.get('task_id') else ''}; restarted?)")
            elif now > t.lease_deadline:
                graph.retry_or_fail(s, t, s.get(Job, t.job_id), f"no result within {lease:.0f}s lease")
        for tid in list(_unheld_since):  # forget tasks that found a holder or finished
            if tid not in still_unheld:
                del _unheld_since[tid]
        s.commit()

def watchdog_loop():
    if not CFG.get("watchdog", True):   # tests drive check_once() themselves
        return
    while True:
        try:
            check_once()
        except Exception as e:          # never let the watchdog thread die
            print("watchdog error:", e)
        time.sleep(5)
