"""VC_CORS_ORIGINS: optional CORS for the console served from another origin (e.g. a Vercel link with
?api=<control API>). Unset/empty = no CORS middleware (unchanged behaviour). No Redis needed: control.main
is re-imported with the variable set, and only the CORS layer and the "/" redirect are exercised (no startup)."""
import importlib

import pytest
from fastapi.testclient import TestClient

import control.main

ORIGIN = "http://localhost:5500"


def fresh_app(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("VC_CORS_ORIGINS", raising=False)
    else:
        monkeypatch.setenv("VC_CORS_ORIGINS", value)
    return importlib.reload(control.main).app


@pytest.fixture(autouse=True)
def restore_main(monkeypatch):
    yield
    monkeypatch.delenv("VC_CORS_ORIGINS", raising=False)
    importlib.reload(control.main)       # leave the module as the other tests expect it


def preflight(app, origin):
    return TestClient(app).options("/api/overview", headers={
        "Origin": origin, "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "content-type"})


def test_cors_origins_parsing():
    assert control.main.cors_origins(None) == []
    assert control.main.cors_origins("") == []
    assert control.main.cors_origins(" , ") == []
    assert control.main.cors_origins(" https://a.vercel.app/ ,http://localhost:5500") == [
        "https://a.vercel.app", "http://localhost:5500"]


@pytest.mark.parametrize("value", [None, ""])
def test_no_cors_by_default(monkeypatch, value):
    app = fresh_app(monkeypatch, value)
    r = TestClient(app).get("/", headers={"Origin": ORIGIN}, follow_redirects=False)
    assert "access-control-allow-origin" not in r.headers
    assert "access-control-allow-origin" not in preflight(app, ORIGIN).headers


def test_cors_allows_listed_origin_only(monkeypatch):
    app = fresh_app(monkeypatch, f"https://vc-console.vercel.app, {ORIGIN}/")
    ok = preflight(app, ORIGIN)
    assert ok.status_code == 200
    assert ok.headers["access-control-allow-origin"] == ORIGIN
    assert "GET" in ok.headers["access-control-allow-methods"]
    assert "content-type" in ok.headers["access-control-allow-headers"].lower()
    r = TestClient(app).get("/", headers={"Origin": ORIGIN}, follow_redirects=False)
    assert r.headers["access-control-allow-origin"] == ORIGIN
    bad = preflight(app, "https://evil.example")
    assert bad.status_code == 400
    assert "access-control-allow-origin" not in bad.headers
