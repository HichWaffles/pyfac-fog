"""The class host's join desk (host/dashboard/joining.py) without an orchestrator: the code gate, its rate limit, and
what a laptop gets back. The tokens come from a stand-in for the orchestrator's API."""

from __future__ import annotations

import pytest

from host.dashboard import joining, orchestrator
from host.dashboard.settings import CONFIG


@pytest.fixture
def made(tmp_path, monkeypatch) -> list[str]:
    """The enrollment tokens asked of the orchestrator, by worker name."""
    ca = tmp_path / "ca.crt"
    ca.write_text("-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----\n")
    for key, value in {"code": "4821", "host_ip": "192.168.1.20", "ca": ca, "invites_only": False}.items():
        monkeypatch.setitem(CONFIG, key, value)
    tokens: list[str] = []
    monkeypatch.setattr(orchestrator, "enroll_token", lambda name: tokens.append(name) or f"token-{name}")
    monkeypatch.setattr(joining, "_wrong_codes", {})
    return tokens


def join(code: str, name: str, client: str, **workers: bool) -> tuple[int, dict]:
    return joining.join_answer({"code": code, "name": name, **workers}, client)


def test_the_right_code_gets_one_token_per_worker_asked(made):
    status, answer = join("4821", "ali", "10.0.0.5", llm=True, embed=False)
    assert status == 200
    assert answer["orchestrator"] == "192.168.1.20" and answer["tls_name"] == "pyfac-class"
    assert answer["llm_token"] == "token-ali-llm" and answer["embed_token"] == ""
    assert "BEGIN CERTIFICATE" in answer["ca_pem"]
    assert made == ["ali-llm"]


def test_a_wrong_code_gets_nothing_and_guessing_is_limited(made):
    for _ in range(joining.CODE_ATTEMPTS_PER_MINUTE):
        assert join("0000", "eve", "10.0.0.9", llm=True)[0] == 403
    assert join("4821", "eve", "10.0.0.9", llm=True)[0] == 429
    assert join("4821", "ali", "10.0.0.5", llm=True)[0] == 200, "others unaffected"
    assert made == ["ali-llm"]


def test_names_are_checked(made):
    assert join("4821", "a b; rm", "10.0.0.5", llm=True)[0] == 400
    assert made == []


def test_no_certificate_yet_means_not_started(made):
    CONFIG["ca"].unlink()
    assert join("4821", "ali", "10.0.0.5", llm=True)[0] == 503


def test_invites_only_turns_the_code_off(made, monkeypatch):
    monkeypatch.setitem(CONFIG, "invites_only", True)
    assert join("4821", "ali", "10.0.0.5", llm=True)[0] == 403
    assert made == []


def test_an_invite_lasts_fourteen_days(made, monkeypatch):
    from orchestrator.api import MAX_ENROLLMENT_TTL_S

    asked: dict[str, int] = {}
    monkeypatch.setattr(orchestrator, "enroll_token", lambda name, ttl_s=3600: asked.setdefault(name, ttl_s) and "t")
    text = joining.invite("ali")
    assert asked == {"ali-llm": 14 * 86400, "ali-embed": 14 * 86400}
    assert max(asked.values()) <= MAX_ENROLLMENT_TTL_S, "the orchestrator would cut it short"
    assert "Works once, for 14 days." in text and text.rstrip().endswith("-----END CERTIFICATE-----")
