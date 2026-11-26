"""The class host's join desk (host/server.py) without an orchestrator: the code gate, its rate limit, and what a
laptop gets back. The tokens come from a stand-in for the orchestrator's API."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

HOST = Path(__file__).resolve().parent.parent / "host"


@pytest.fixture
def desk(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("class_host_server", HOST / "server.py")
    server = importlib.util.module_from_spec(spec)
    sys.modules["class_host_server"] = server
    spec.loader.exec_module(server)
    ca = tmp_path / "ca.crt"
    ca.write_text("-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----\n")
    server.CONFIG.update(code="4821", host_ip="192.168.1.20", ca=ca, jobs=tmp_path / "jobs.json")
    made = []
    monkeypatch.setattr(server, "enroll_token", lambda name: made.append(name) or f"token-{name}")
    server._failures.clear()
    return server, made


def test_the_right_code_gets_one_token_per_worker_asked(desk):
    server, made = desk
    status, answer = server.join_answer({"code": "4821", "name": "ali", "llm": True, "embed": False}, "10.0.0.5")
    assert status == 200
    assert answer["orchestrator"] == "192.168.1.20" and answer["tls_name"] == "pyfac-class"
    assert answer["llm_token"] == "token-ali-llm" and answer["embed_token"] == ""
    assert "BEGIN CERTIFICATE" in answer["ca_pem"]
    assert made == ["ali-llm"]


def test_a_wrong_code_gets_nothing_and_guessing_is_limited(desk):
    server, made = desk
    for _ in range(8):
        assert server.join_answer({"code": "0000", "name": "eve", "llm": True}, "10.0.0.9")[0] == 403
    assert server.join_answer({"code": "4821", "name": "eve", "llm": True}, "10.0.0.9")[0] == 429
    assert server.join_answer({"code": "4821", "name": "ali", "llm": True}, "10.0.0.5")[0] == 200, "others unaffected"
    assert made == ["ali-llm"]


def test_names_are_checked(desk):
    server, made = desk
    assert server.join_answer({"code": "4821", "name": "a b; rm", "llm": True}, "10.0.0.5")[0] == 400
    assert made == []


def test_no_certificate_yet_means_not_started(desk):
    server, _ = desk
    server.CONFIG["ca"].unlink()
    assert server.join_answer({"code": "4821", "name": "ali", "llm": True}, "10.0.0.5")[0] == 503
