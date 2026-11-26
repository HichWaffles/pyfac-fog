"""The orchestrator's request log (extractor/orchestrator/traffic.py, the API's middleware) and its scoring endpoint,
with FastAPI's test client over a stand-in app: no database."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from orchestrator.api import build_api
from orchestrator.settings import Settings
from orchestrator.traffic import Traffic


def client():
    app = SimpleNamespace(settings=Settings(api_key="k"), traffic=Traffic(size=50), nodes={}, decisions=[])
    return TestClient(build_api(app)), app


def test_calls_are_recorded_with_who_made_them_and_polling_marked_routine():
    c, app = client()
    assert c.get("/healthz", headers={"X-Caller": "dashboard"}).status_code == 200
    assert c.get("/admin/decisions", headers={"Authorization": "Bearer k", "X-Caller": "dashboard"}).status_code == 200
    assert c.get("/admin/decisions").status_code == 401
    events = list(app.traffic.events)
    assert [(e["dir"], e["channel"], e["what"], e["status"]) for e in events] == [
        ("in", "http", "GET /healthz", 200),
        ("in", "http", "GET /admin/decisions", 200),
        ("in", "http", "GET /admin/decisions", 401),
    ]
    assert events[0]["peer"] == "dashboard" and events[0]["routine"] and events[0]["ms"] is not None
    assert events[2]["peer"] == "testclient", "without X-Caller: the caller's address"


def test_reading_the_log_isnt_logged_and_reads_only_whats_new():
    c, app = client()
    c.get("/healthz")
    first = c.get("/admin/traffic", headers={"Authorization": "Bearer k"}).json()
    assert [e["what"] for e in first["events"]] == ["GET /healthz"]
    again = c.get(f"/admin/traffic?after={first['seq']}", headers={"Authorization": "Bearer k"}).json()
    assert again["events"] == [], "the log's own reads aren't in it"


def test_the_log_keeps_the_latest():
    t = Traffic(size=3)
    for i in range(5):
        t.note("out", "session", "ali-llm", f"m{i}")
    assert [e["what"] for e in t.events] == ["m2", "m3", "m4"] and t.seq == 5
    assert [e["what"] for e in t.since(3)["events"]] == ["m3", "m4"], "events are numbered from 1"


def test_scoring_says_how_a_laptop_is_chosen():
    c, _ = client()
    s = c.get("/admin/scoring", headers={"Authorization": "Bearer k"}).json()
    assert set(s["weights"]["extract"]) == set("RSLANQFCD")
    for cls, w in s["weights"].items():
        assert abs(sum(w.values()) - 1.0) < 1e-9, cls
    assert s["classes"]["extract.experience"] == "extract" and s["explore_c"] == 0.1
