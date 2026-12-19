"""API tests for the INTEGRATION_ISSUES fixes: migration, dev_mode (#4), cancel (#11), event ts (#12).
Needs a Redis on localhost (database 15 is flushed); skipped if none is running."""
import base64, json, os, sqlite3, time
import pytest
import redis as redis_lib

from control.config import CFG

try:
    redis_lib.Redis.from_url(CFG["redis_url"]).ping()
except Exception:
    pytest.skip("no Redis at " + CFG["redis_url"], allow_module_level=True)

from fastapi.testclient import TestClient
from control import infra
from control.main import app

DB = CFG["db_url"].removeprefix("sqlite:///")

@pytest.fixture(scope="module")
def client():
    infra.r.flushdb()                   # database 15 only
    with TestClient(app) as c:          # runs startup: init_db (+ migration), blob folder
        yield c
    infra.r.flushdb()

def submit(client, sensitivity="low", data=b"hello"):
    r = client.post("/jobs", json={"program": "hash_loop", "sensitivity": sensitivity,
                                   "input_b64": base64.b64encode(data).decode()})
    assert r.status_code == 200, r.text
    return r.json()

def pop(job, kind=None):
    """Take one queued task of this job (as a worker would), optionally of one kind."""
    q = f"q:{job['pool']}"
    for raw in infra.r.lrange(q, 0, -1):
        m = json.loads(raw)
        if m["job_id"] == job["job_id"] and kind in (None, m["kind"]):
            infra.r.lrem(q, 1, raw)
            return m
    raise AssertionError(f"no queued {kind or ''} task for {job['job_id']}")

def done(client, msg, **extra):
    body = {"task_id": msg["task_id"], "status": "ok", "worker_id": "test-w", "pool": msg["pool"],
            "started_at": time.time() - 1, "ended_at": time.time(), "output_key": msg.get("output_key"), **extra}
    assert client.post(f"/tasks/{msg['task_id']}/done", json=body).status_code == 200

def columns(table):
    return {row[1] for row in sqlite3.connect(DB).execute(f"PRAGMA table_info({table})")}


def test_migration_adds_columns_to_an_old_db(client):
    assert "dev_mode" in columns("job") and "dev_mode" in columns("task")


def test_dev_mode_marks_task_and_job(client):
    real = submit(client); m = pop(real, "execute")
    done(client, m, segments=2, cycles=1 << 20, dev_mode=False)
    fake = submit(client); m2 = pop(fake, "execute")
    done(client, m2, segments=2, cycles=1 << 20, dev_mode=True)
    legacy = submit(client); m3 = pop(legacy, "execute")
    done(client, m3, segments=2, cycles=1 << 20)          # worker without the field
    assert client.get(f"/jobs/{real['job_id']}").json()["dev_mode"] is False
    assert client.get(f"/jobs/{fake['job_id']}").json()["dev_mode"] is True
    assert client.get(f"/jobs/{legacy['job_id']}").json()["dev_mode"] is None
    assert client.get(f"/jobs/{fake['job_id']}/cost").json()["dev_mode"] is True
    # one fake proof taints the job even if later tasks are real
    p = pop(fake, "prove"); done(client, p, dev_mode=False)
    assert client.get(f"/jobs/{fake['job_id']}").json()["dev_mode"] is True
    for j in (real, fake, legacy):
        client.post(f"/jobs/{j['job_id']}/cancel")


def test_cancel_queued_high_job(client):
    j = submit(client, "high")
    jid, q = j["job_id"], f"q:{j['pool']}"
    assert infra.r.llen(q) == 1 and infra.r.exists(f"jobkey:{jid}")
    out = client.post(f"/jobs/{jid}/cancel", json={"reason": "test"}).json()
    assert out == {"job_id": jid, "status": "cancelled", "removed_from_queue": 1, "changed": True}
    assert infra.r.llen(q) == 0 and not infra.r.exists(f"jobkey:{jid}")
    assert not os.path.exists(os.path.join(CFG["blob_dir"], j["pool"], "jobs", jid))
    st = client.get(f"/jobs/{jid}").json()
    assert st["status"] == "cancelled" and st["error"] == "test" and st["tasks"]["cancelled"] == 1
    assert client.post(f"/jobs/{jid}/cancel").json()["changed"] is False      # already ended
    assert client.get("/metrics").json()["jobs"]["cancelled"] >= 1
    kinds = [r[0] for r in sqlite3.connect(DB).execute("select kind from event where job_id=?", (jid,))]
    assert "cancel" in kinds


def test_cancel_running_job_ignores_late_result(client):
    j = submit(client); jid = j["job_id"]
    m = pop(j, "execute")              # a worker took the execute task
    client.post(f"/jobs/{jid}/cancel")
    infra.put(f"{j['pool']}/jobs/{jid}/seg/0.bin", b"written after cancel")
    done(client, m, segments=3, cycles=3 << 19)      # its late result
    assert client.get(f"/jobs/{jid}").json()["status"] == "cancelled"
    assert not any(json.loads(x)["job_id"] == jid for x in infra.r.lrange(f"q:{j['pool']}", 0, -1))  # no proves pushed
    assert not os.path.exists(os.path.join(CFG["blob_dir"], j["pool"], "jobs", jid))


def test_cancel_unknown_job_is_404(client):
    assert client.post("/jobs/j_nope/cancel").status_code == 404


def test_event_timestamps(client):
    def last_ts(msg):
        return sqlite3.connect(DB).execute("select ts, data from event where message=?", (msg,)).fetchone()
    client.post("/events", json={"kind": "scaling", "message": "e-explicit", "ts": 1000.5})
    client.post("/events", json={"kind": "scaling", "message": "e-decided", "data": {"decided_at": 2000.25}})
    before = time.time()
    client.post("/events", json={"kind": "scaling", "message": "e-now", "data": {"ts": "kept"}})
    assert last_ts("e-explicit")[0] == 1000.5
    assert last_ts("e-decided")[0] == 2000.25
    ts, data = last_ts("e-now")
    assert ts >= before and json.loads(data)["data_ts"] == "kept"


@pytest.mark.parametrize("sensitivity, pool", [("high", "private"), ("medium", "confidential"), ("low", "public")])
def test_storage_keys_start_with_the_pool(client, sensitivity, pool):
    """Contracts addition 12 (issue 16): every key of a job is <pool>/jobs/<job_id>/..., through the whole
    task graph, and the finished job keeps only its receipt and journal under that prefix."""
    j = submit(client, sensitivity); jid = j["job_id"]
    assert j["pool"] == pool
    prefix = f"{pool}/jobs/{jid}/"
    assert os.path.exists(os.path.join(CFG["blob_dir"], pool, "jobs", jid, "input.bin"))
    seen = []
    def run(kind, **extra):
        m = pop(j, kind); seen.append(m)
        assert m["pool"] == pool
        for k in ("input_key", "segment_key", "left_key", "right_key", "output_key"):
            assert k not in m or m[k].startswith(prefix), (k, m[k])
        if kind == "finalize":
            infra.put(m["output_key"], b"receipt")
        done(client, m, **extra)
    run("execute", segments=2, cycles=1 << 20, dev_mode=True)
    infra.put(f"{prefix}journal.bin", b"journal")             # as the worker would
    run("prove"); run("prove"); run("join"); run("finalize")
    assert [m["kind"] for m in seen] == ["execute", "prove", "prove", "join", "finalize"]
    st = client.get(f"/jobs/{jid}").json()
    assert st["status"] == "done"
    assert (st["receipt_key"], st["journal_key"]) == (f"{prefix}receipt.bin", f"{prefix}journal.bin")
    left = sorted(os.path.relpath(os.path.join(d, f), CFG["blob_dir"]).replace(os.sep, "/")
                  for d, _, fs in os.walk(CFG["blob_dir"]) for f in fs if jid in d)
    assert left == [f"{prefix}journal.bin", f"{prefix}receipt.bin"]
    assert not os.path.exists(os.path.join(CFG["blob_dir"], "jobs", jid))      # nothing at the old path


def test_job_prefix_refuses_odd_names():
    from control import graph
    from control.db import Job
    with pytest.raises(ValueError):
        graph.job_prefix(Job(id="j_1", program="p", sensitivity="low", pool="../private"))
    with pytest.raises(ValueError):
        graph.job_prefix(Job(id="j/../x", program="p", sensitivity="low", pool="public"))
    assert graph.job_prefix(Job(id="j_ab-1", program="p", sensitivity="low", pool="public")) == "public/jobs/j_ab-1/"


def job_status(client, j):
    return client.get(f"/jobs/{j['job_id']}").json()["status"]

@pytest.mark.parametrize("bad", [{}, {"segments": None}, {"segments": 0}, {"segments": -2},
                                 {"segments": 10 ** 6}, {"segments": 2, "cycles": -1}])
def test_bad_execute_report_is_retried_not_stuck(client, bad):
    """Issue 19: an "ok" execute with no usable segment count used to mark the task done, then 500
    on range(None), leaving the job running with nothing queued. Now it is a worker error: requeued."""
    j = submit(client); m = pop(j, "execute")
    done(client, m, **bad)                              # 200, not 500
    assert job_status(client, j) == "queued"
    again = pop(j, "execute")                           # the same execute task is back in the queue
    assert again["task_id"] == m["task_id"]
    done(client, again, segments=2, cycles=1 << 20)     # a good report then works as before
    assert job_status(client, j) == "running"
    segs = {pop(j, "prove")["segment_key"].rsplit("/", 1)[1] for _ in range(2)}
    assert segs == {"0.bin", "1.bin"}
    client.post(f"/jobs/{j['job_id']}/cancel")

def test_bad_execute_report_fails_the_job_after_max_attempts(client):
    j = submit(client, "high"); jid = j["job_id"]
    for _ in range(CFG["max_attempts"]):
        done(client, pop(j, "execute"), segments=None)
    out = client.get(f"/jobs/{jid}").json()
    assert out["status"] == "failed" and "segments=None" in out["error"]
    assert infra.r.llen(f"q:{j['pool']}") == 0 and not infra.r.exists(f"jobkey:{jid}")
