"""Demo console API (control/ui_api.py) and its input builders (control/demo_inputs.py).
Needs a Redis on localhost (database 15 is flushed); skipped if none is running."""
import base64, importlib.util, json, struct, sys
from pathlib import Path
import pytest
import redis as redis_lib

from control.config import CFG

try:
    redis_lib.Redis.from_url(CFG["redis_url"]).ping()
except Exception:
    pytest.skip("no Redis at " + CFG["redis_url"], allow_module_level=True)

from fastapi.testclient import TestClient
from control import infra, demo_inputs
from control.main import app
from control.tests.test_api import pop, done

REPO = Path(__file__).resolve().parents[2]

@pytest.fixture(scope="module")
def client():
    infra.r.flushdb()
    with TestClient(app) as c:
        yield c
    infra.r.flushdb()

def test_console_page_is_served(client):
    r = client.get("/ui/")
    assert r.status_code == 200 and "Verifiable Cloud" in r.text
    assert client.get("/ui/app.js").status_code == 200
    assert client.get("/", follow_redirects=False).headers["location"] == "/ui/"

def test_overview(client):
    o = client.get("/api/overview").json()
    assert set(o["pools"]) == {"private", "confidential", "public"}
    assert o["pools"]["public"]["rate_usd_per_hour"] == CFG["rates_usd_per_hour"]["public"]
    assert o["programs"]["hash_loop"] is True and o["mode"] in ("hybrid", "all_public", "all_private")

def test_demo_submit_builds_the_hash_loop_input(client):
    r = client.post("/api/demo/submit", json={"program": "hash_loop", "sensitivity": "low", "count": 3, "loops": 250})
    jobs = r.json()["jobs"]
    assert r.status_code == 200 and len(jobs) == 3 and {j["pool"] for j in jobs} == {"public"}
    m = pop({"job_id": jobs[0]["job_id"], "pool": "public"}, "execute")
    assert infra.get(m["input_key"]) == struct.pack("<I", 250)
    for j in jobs:
        client.post(f"/jobs/{j['job_id']}/cancel")

def test_demo_submit_limits(client):
    assert client.post("/api/demo/submit", json={"count": 0}).status_code == 400
    assert client.post("/api/demo/submit", json={"count": 201}).status_code == 400
    assert client.post("/api/demo/submit", json={"loops": 0}).status_code == 400

def test_demo_submit_raw_upload(client):
    raw = b"\x01\x02\x03\x04"
    r = client.post("/api/demo/submit", json={"program": "anything", "sensitivity": "high",
                                               "input_b64": base64.b64encode(raw).decode()}).json()
    j = r["jobs"][0]
    assert j["pool"] == "private"
    client.post(f"/jobs/{j['job_id']}/cancel")

def test_jobs_tasks_events_and_economics_follow_a_whole_job(client):
    j = client.post("/api/demo/submit", json={"sensitivity": "low"}).json()["jobs"][0]
    job = {"job_id": j["job_id"], "pool": j["pool"]}
    done(client, pop(job, "execute"), segments=2, cycles=1 << 20)
    done(client, pop(job, "prove")); done(client, pop(job, "prove"))
    done(client, pop(job, "join")); done(client, pop(job, "finalize"))

    [row] = client.get(f"/api/jobs?ids={j['job_id']}").json()
    assert row["status"] == "done" and row["proven"] == 2 and row["tasks_done"] == 5 and row["cost_usd"] > 0
    kinds = [t["kind"] for t in client.get(f"/api/jobs/{j['job_id']}/tasks").json()]
    assert kinds == ["execute", "prove", "prove", "join", "finalize"]
    assert client.get("/api/jobs/nope/tasks").status_code == 404

    evs = client.get("/api/events?kind=job").json()
    assert any(j["job_id"] == e["job_id"] and "done" in e["message"] for e in evs)
    after = client.get("/api/events").json()[-1]["id"]
    assert client.get(f"/api/events?after={after}").json() == []

    e = client.get(f"/api/economics?since={row['created_at'] - 0.001}").json()
    assert e["jobs"] == 1 and e["segments"] == 2 and e["by_sensitivity"]["low"]["segments"] == 2
    assert e["total_usd"] == pytest.approx(row["cost_usd"], abs=1e-6)
    assert e["if_all_in"]["private"] > e["if_all_in"]["public"]

def test_inputs_match_bench_make_inputs():
    """The console and the experiments must send the same bytes for the same program."""
    spec = importlib.util.spec_from_file_location("make_inputs", REPO / "bench" / "make_inputs.py")
    if spec is None or not (REPO / "bench" / "make_inputs.py").is_file():
        pytest.skip("bench/make_inputs.py not here")
    mi = importlib.util.module_from_spec(spec); spec.loader.exec_module(mi)
    assert demo_inputs.hash_loop(100) == struct.pack("<I", 100)
    if demo_inputs.available()["agent_safety_check"]:
        action = demo_inputs.safety_action()
        model = json.loads((REPO / "guests/agent_safety/weights.json").read_text())
        want = mi.safety_input(json.dumps(action, separators=(",", ":")),
                               (REPO / "guests/agent_safety/policy.json").read_text(), model["weights"], model["bias_s"])
        assert demo_inputs.agent_safety_check(action) == want
    if demo_inputs.available()["fraud_check"]:
        fm = json.loads((REPO / "guests/fraud/weights.json").read_text())
        rows = [r["x"] for r in json.loads((REPO / "guests/fraud/test_transactions.json").read_text())]
        assert demo_inputs.fraud_check() == mi.fraud_input(fm["weights"], fm["bias_s2"], rows)


class FakeBank:
    """Stands in for DemoBank's POST /transfer: records what it was sent."""
    def __init__(self, status=200, answer=None):
        self.status, self.answer, self.sent = status, answer or {"accepted": True}, []
    def post(self, url, json=None, timeout=None):
        import httpx
        self.sent.append((url, json))
        return httpx.Response(self.status, json=self.answer, request=httpx.Request("POST", url))

def test_safety_submit_returns_the_action_only_to_the_caller(client):
    if not demo_inputs.available()["agent_safety_check"]:
        pytest.skip("guests/ not here")
    r = client.post("/api/demo/submit", json={"program": "agent_safety_check", "sensitivity": "high",
                                               "transfer": {"to": "ACC-2042", "amount_pkr": 700, "memo": "rent"}}).json()
    j = r["jobs"][0]
    assert j["action"]["amount_pkr"] == 700 and j["action"]["nonce"].startswith("demo-")
    evs = client.get("/api/events?kind=placement").json()
    assert not any("ACC-2042" in json.dumps(e) for e in evs)        # never stored by the control plane
    client.post(f"/jobs/{j['job_id']}/cancel")

def test_bank_proxy_sends_the_receipt_of_a_done_job(client, monkeypatch):
    from control import ui_api
    j = client.post("/api/demo/submit", json={"sensitivity": "low"}).json()["jobs"][0]
    job = {"job_id": j["job_id"], "pool": j["pool"]}
    done(client, pop(job, "execute"), segments=1, cycles=1)
    done(client, pop(job, "prove"))
    fin = pop(job, "finalize"); infra.put(fin["output_key"], b"RECEIPT")   # as the worker would
    infra.put(fin["output_key"].replace("receipt.bin", "journal.bin"), b"J")
    done(client, fin)
    bank = FakeBank(200, {"accepted": True, "amount_pkr": 5})
    monkeypatch.setattr(ui_api.httpx, "post", bank.post)
    action = {"type": "transfer", "from": "ACC-1001", "to": "ACC-2042", "amount_pkr": 5, "memo": "x", "nonce": "n1", "ts": 1}
    out = client.post("/api/demo/bank", json={"job_id": j["job_id"], "action": action}).json()
    assert out["bank_status"] == 200 and out["sent_receipt"] is True
    url, body = bank.sent[0]
    assert url.endswith("/transfer") and body["action"] == action and base64.b64decode(body["receipt_b64"]) == b"RECEIPT"

def test_bank_proxy_without_receipt_and_errors(client, monkeypatch):
    from control import ui_api
    j = client.post("/api/demo/submit", json={"sensitivity": "low"}).json()["jobs"][0]
    client.post(f"/jobs/{j['job_id']}/cancel")                        # no receipt will ever exist
    bank = FakeBank(403, {"accepted": False, "detail": "no valid safety proof", "reason": "no receipt"})
    monkeypatch.setattr(ui_api.httpx, "post", bank.post)
    out = client.post("/api/demo/bank", json={"job_id": j["job_id"], "action": {"type": "transfer"}}).json()
    assert out["bank_status"] == 403 and out["sent_receipt"] is False and "receipt_b64" not in bank.sent[0][1]
    assert client.post("/api/demo/bank", json={"job_id": "nope", "action": {}}).status_code == 404
    def down(*a, **k):
        import httpx
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(ui_api.httpx, "post", down)
    assert client.post("/api/demo/bank", json={"job_id": j["job_id"], "action": {}}).status_code == 502
