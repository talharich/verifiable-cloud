"""Tunnel lock (control/public_guard.py): requests that came through a public tunnel may only reach the
console's routes, with x-vc-token = VC_PUBLIC_TOKEN. Direct requests are unchanged. Only routes that stop
before Redis/DB are exercised (static files, refusals, the submit count check)."""
import importlib

import pytest
from fastapi.testclient import TestClient

import control.main
from control.public_guard import decide

TOKEN = "s3cret-token"
TUN = {"cf-connecting-ip": "203.0.113.9"}          # what cloudflared adds
ORIGIN = "https://vc-console.vercel.app"


def fresh_app(monkeypatch, token=None, cors=None):
    for name, value in (("VC_PUBLIC_TOKEN", token), ("VC_CORS_ORIGINS", cors)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    return TestClient(importlib.reload(control.main).app)


@pytest.fixture(autouse=True)
def restore_main(monkeypatch):
    yield
    monkeypatch.delenv("VC_PUBLIC_TOKEN", raising=False)
    monkeypatch.delenv("VC_CORS_ORIGINS", raising=False)
    importlib.reload(control.main)


def test_decide_table():
    tok = {**TUN, "x-vc-token": TOKEN}
    # direct requests (laptop, compose, Tailscale workers): never touched
    assert decide("POST", "/tasks/t1/done", {}, TOKEN) is None
    assert decide("POST", "/tasks/t1/done", {}, "") is None
    # any proxy header counts as the tunnel
    for h in ("cf-connecting-ip", "cf-ray", "x-forwarded-for", "forwarded"):
        assert decide("POST", "/tasks/t1/done", {h: "x"}, TOKEN)[0] == 403
    # static console files: no token needed
    for p in ("/", "/ui", "/ui/", "/ui/app.js"):
        assert decide("GET", p, TUN, TOKEN) is None
    # console routes: token needed and must match
    console = [("GET", "/api/overview"), ("GET", "/api/jobs"), ("GET", "/api/jobs/abc/tasks"),
               ("GET", "/api/events"), ("GET", "/api/economics"), ("POST", "/api/demo/submit"),
               ("POST", "/api/demo/bank"), ("GET", "/jobs/abc/receipt"), ("POST", "/jobs/abc/cancel"),
               ("POST", "/admin/mode/hybrid")]
    for m, p in console:
        assert decide(m, p, tok, TOKEN) is None, (m, p)
        assert decide(m, p, TUN, TOKEN)[0] == 401, (m, p)
        assert decide(m, p, {**TUN, "x-vc-token": "wrong"}, TOKEN)[0] == 401, (m, p)
        assert decide(m, p, tok, "")[0] == 403, (m, p)          # no token configured = public access off
    # never through the tunnel, even with the token
    for m, p in [("POST", "/tasks/t1/done"), ("POST", "/jobs"), ("POST", "/events"), ("GET", "/workers"),
                 ("GET", "/metrics"), ("GET", "/jobs/abc"), ("GET", "/jobs/abc/cost"), ("GET", "/docs"),
                 ("GET", "/openapi.json"), ("POST", "/api/overview"), ("GET", "/api/jobs/a/b/tasks")]:
        assert decide(m, p, tok, TOKEN)[0] == 403, (m, p)
    # CORS preflight passes (browsers send no custom headers on it)
    assert decide("OPTIONS", "/api/overview", TUN, TOKEN) is None


def test_direct_requests_unchanged(monkeypatch):
    c = fresh_app(monkeypatch)
    assert c.get("/", follow_redirects=False).status_code == 307
    assert c.post("/api/demo/submit", json={"count": 0}).status_code == 400   # reaches the handler (count check, no work done)


def test_through_tunnel(monkeypatch):
    c = fresh_app(monkeypatch, token=TOKEN)
    assert c.get("/ui/", headers=TUN).status_code == 200                   # console page itself
    r = c.post("/api/demo/submit", json={}, headers=TUN)
    assert r.status_code == 401 and "token" in r.json()["detail"]
    assert c.post("/api/demo/submit", json={"count": 0}, headers={**TUN, "x-vc-token": TOKEN}).status_code == 400
    assert c.post("/tasks/t1/done", json={}, headers={**TUN, "x-vc-token": TOKEN}).status_code == 403
    assert c.get("/docs", headers={**TUN, "x-vc-token": TOKEN}).status_code == 403


def test_tunnel_without_token_configured(monkeypatch):
    c = fresh_app(monkeypatch, token="  ")
    r = c.get("/api/overview", headers={**TUN, "x-vc-token": "  "})
    assert r.status_code == 403 and "VC_PUBLIC_TOKEN" in r.json()["detail"]


def test_refusal_carries_cors_headers(monkeypatch):
    c = fresh_app(monkeypatch, token=TOKEN, cors=ORIGIN)
    r = c.get("/api/overview", headers={**TUN, "Origin": ORIGIN})
    assert r.status_code == 401
    assert r.headers["access-control-allow-origin"] == ORIGIN             # browser can read the reason
    pre = c.options("/api/overview", headers={**TUN, "Origin": ORIGIN, "Access-Control-Request-Method": "GET",
                                              "Access-Control-Request-Headers": "content-type,x-vc-token"})
    assert pre.status_code == 200 and "x-vc-token" in pre.headers["access-control-allow-headers"].lower()
