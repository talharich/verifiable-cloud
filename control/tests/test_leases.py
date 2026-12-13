"""Lease watchdog (INTEGRATION_ISSUES #14), driven with a fake clock. Needs a local Redis (database 15)."""
import base64, json, time
import pytest
import redis as redis_lib

from control.config import CFG

try:
    redis_lib.Redis.from_url(CFG["redis_url"]).ping()
except Exception:
    pytest.skip("no Redis at " + CFG["redis_url"], allow_module_level=True)

from fastapi.testclient import TestClient
from sqlmodel import Session
from control import infra, leases
from control.db import engine, Task
from control.main import app

GRACE = CFG["orphan_grace_s"]

@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c

@pytest.fixture(autouse=True)
def clean_redis():
    infra.r.flushdb()                   # database 15 only
    yield
    infra.r.flushdb()

def submit(client):
    r = client.post("/jobs", json={"program": "hash_loop", "sensitivity": "low",
                                   "input_b64": base64.b64encode(b"x").decode()})
    return r.json()

def take(job):
    """A worker BLPOPs the job's execute task."""
    raw = infra.r.lpop(f"q:{job['pool']}")
    return json.loads(raw)

def heartbeat(worker_id, pool, task_id=None):
    infra.r.set(f"worker:{worker_id}", json.dumps({"worker_id": worker_id, "pool": pool,
                "state": "busy" if task_id else "idle", "task_id": task_id}), ex=15)

def task(task_id):
    with Session(engine) as s:
        t = s.get(Task, task_id)
        return t.status, t.attempt, t.worker_id

def queued_ids():
    return infra.queued_task_ids()


def test_task_still_in_queue_is_left_alone(client):
    j = submit(client)
    tid = json.loads(infra.r.lindex(f"q:{j['pool']}", 0))["task_id"]
    t0 = time.time()
    for dt in (0, GRACE + 1, 10 * GRACE):
        leases.check_once(t0 + dt)
    assert task(tid) == ("queued", 1, None) and tid in queued_ids()


def test_popped_then_died_before_first_heartbeat_is_requeued(client):
    j = submit(client); m = take(j)            # popped, and the worker died: no heartbeat ever
    t0 = time.time()
    leases.check_once(t0)                      # first sighting starts the grace period
    leases.check_once(t0 + GRACE - 1)
    assert task(m["task_id"]) == ("queued", 1, None) and m["task_id"] not in queued_ids()
    leases.check_once(t0 + GRACE + 1)
    assert task(m["task_id"])[:2] == ("queued", 2)          # attempt 2, pushed back
    assert m["task_id"] in queued_ids()


def test_popped_with_busy_heartbeat_becomes_running(client):
    j = submit(client); m = take(j)
    heartbeat("w-ok", j["pool"], m["task_id"])
    t0 = time.time()
    lease = CFG["expected_seconds"]["execute"] * CFG["lease_multiplier"]
    assert GRACE + 1 < lease
    for dt in (0, 1, GRACE + 1):            # held the whole time: never treated as lost
        leases.check_once(t0 + dt)
    assert task(m["task_id"]) == ("running", 1, "w-ok")
    leases.check_once(t0 + lease + 1)       # the normal lease still applies
    assert task(m["task_id"])[:2] == ("queued", 2)


def test_restarted_worker_frees_its_task_without_waiting_for_the_lease(client):
    j = submit(client); m = take(j)
    heartbeat("w-restart", j["pool"], m["task_id"])
    t0 = time.time()
    leases.check_once(t0)
    assert task(m["task_id"])[0] == "running"
    heartbeat("w-restart", j["pool"])          # came back under the same id, idle, without the task
    leases.check_once(t0 + 1)
    assert task(m["task_id"])[:2] == ("running", 1)        # grace period
    leases.check_once(t0 + 1 + GRACE + 1)                  # well before the 3x lease would expire
    assert task(m["task_id"])[:2] == ("queued", 2) and m["task_id"] in queued_ids()


def test_worker_on_another_task_frees_the_old_one(client):
    j = submit(client); m = take(j)
    heartbeat("w-moved", j["pool"], m["task_id"])
    t0 = time.time()
    leases.check_once(t0)
    heartbeat("w-moved", j["pool"], "t_other")
    leases.check_once(t0 + 1)
    leases.check_once(t0 + 2 + GRACE)
    assert task(m["task_id"])[:2] == ("queued", 2)


def test_dead_heartbeat_still_requeues_at_once(client):
    j = submit(client); m = take(j)
    heartbeat("w-dead", j["pool"], m["task_id"])
    t0 = time.time()
    leases.check_once(t0)
    infra.r.delete("worker:w-dead")            # heartbeat expired
    leases.check_once(t0 + 1)
    assert task(m["task_id"])[:2] == ("queued", 2)
