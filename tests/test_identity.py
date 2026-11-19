"""A laptop back after more than a day offline: its 24-hour certificate expired, and renewing needs a live session.
The worker enrolls again with a new invite's token, or stops saying what to do. Fake models and a fake enrollment;
nothing connects anywhere."""
from __future__ import annotations

import asyncio
import datetime as dt
import socket

import grpc
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import pyfac_fog.agent as fog_agent
from node.agent import Agent
from pyfac_fog.agent import EXPIRED_MESSAGE, FogAgent, IdentityExpired, fog_parser


class NoLLM:
    model = "fake"
    context_tokens = 4096


class NoEmbedder:
    model_id = "fake-embed"
    dim = 256


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_agent(tmp_path, *extra: str) -> FogAgent:
    args = fog_parser().parse_args(["--name", "gharbi-llm", "--data-dir", str(tmp_path / "node"), *extra])
    return FogAgent(args, llm=NoLLM(), embedder=NoEmbedder())


def write_identity(directory, hours: float) -> bytes:
    """The identity a worker keeps in its Docker volume, with a certificate that ends `hours` from now."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "node")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=13))
            .not_valid_after(now + dt.timedelta(hours=hours)).sign(key, hashes.SHA256()))
    directory.mkdir(parents=True, exist_ok=True)
    pem = cert.public_bytes(serialization.Encoding.PEM)
    (directory / "node.crt").write_bytes(pem)
    (directory / "node.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                           serialization.NoEncryption()))
    (directory / "keys.json").write_text("[]")
    (directory / "ca.crt").write_text("the CA of the first join")
    return pem


@pytest.fixture
def enrollments(monkeypatch):
    """Agent.enroll without the network: records each call and writes a fresh 24-hour identity, or raises."""
    calls: list[dict] = []
    outcome: dict = {"error": None}

    async def fake_enroll(agent):
        calls.append({"token": agent.args.enroll_token, "had_crt": (agent.dir / "node.crt").exists()})
        if (agent.dir / "node.crt").exists():               # what the real one does with an identity: keeps it
            return
        if outcome["error"] is not None:
            agent._key()                                     # the real one makes a fresh key first
            (agent.dir / "node.crt").write_text("half written")
            raise outcome["error"]
        write_identity(agent.dir, 24)

    monkeypatch.setattr(Agent, "enroll", fake_enroll)
    monkeypatch.delenv("ENROLLMENT_TOKEN", raising=False)
    return calls, outcome


def rpc_error(code: grpc.StatusCode, details: str) -> grpc.aio.AioRpcError:
    return grpc.aio.AioRpcError(code, grpc.aio.Metadata(), grpc.aio.Metadata(), details=details)


async def test_an_expired_certificate_enrolls_again_with_the_invites_token(tmp_path, enrollments):
    calls, _ = enrollments
    old = write_identity(tmp_path / "node", -24 * 12)                   # joined twelve days ago
    agent = make_agent(tmp_path, "--enroll-token", "new-invite-token")
    await agent.enroll()
    # Enrolled again from a clean identity, then the agent's own enroll loads the new orchestrator keys.
    assert calls == [{"token": "new-invite-token", "had_crt": False}, {"token": "new-invite-token", "had_crt": True}]
    assert agent._cert_expires_in_h() > 23 and (agent.dir / "node.crt").read_bytes() != old
    assert (agent.dir / "node.crt.expired").read_bytes() == old         # the old one is kept aside
    assert {p.name for p in agent.dir.glob("*.expired")} == {"node.crt.expired", "node.key.expired",
                                                             "keys.json.expired", "ca.crt.expired"}
    assert agent.state == "enrolling"                                   # session() moves it on to connecting


async def test_a_certificate_with_minutes_left_counts_as_expired(tmp_path, enrollments):
    calls, _ = enrollments
    write_identity(tmp_path / "node", 2 / 60)
    agent = make_agent(tmp_path, "--enroll-token", "new-invite-token")
    await agent.enroll()
    assert calls[0]["had_crt"] is False and agent._cert_expires_in_h() > 23


async def test_minutes_left_and_no_token_keeps_trying_with_the_old_one(tmp_path, enrollments):
    calls, _ = enrollments
    old = write_identity(tmp_path / "node", 2 / 60)                    # a session may still renew it
    agent = make_agent(tmp_path)
    await agent.enroll()
    assert calls == [{"token": None, "had_crt": True}] and (agent.dir / "node.crt").read_bytes() == old


async def test_an_expired_certificate_without_a_token_stops_with_a_clear_message(tmp_path, enrollments):
    calls, _ = enrollments
    old = write_identity(tmp_path / "node", -30)
    agent = make_agent(tmp_path)
    with pytest.raises(IdentityExpired) as exc:
        await agent.run()                                               # PULL_MODELS unset: straight to enroll
    assert str(exc.value) == EXPIRED_MESSAGE and calls == []
    assert (agent.dir / "node.crt").read_bytes() == old and not list(agent.dir.glob("*.expired"))


async def test_a_refused_token_puts_the_old_identity_back_and_says_the_same(tmp_path, enrollments):
    calls, outcome = enrollments
    old = write_identity(tmp_path / "node", -30)
    outcome["error"] = rpc_error(grpc.StatusCode.UNAUTHENTICATED, "enrollment refused")   # used or expired token
    agent = make_agent(tmp_path, "--enroll-token", "the-token-of-the-first-join")
    with pytest.raises(IdentityExpired) as exc:
        await agent.enroll()
    assert str(exc.value) == EXPIRED_MESSAGE and len(calls) == 1
    assert (agent.dir / "node.crt").read_bytes() == old
    assert (agent.dir / "ca.crt").read_text() == "the CA of the first join"
    assert not list(agent.dir.glob("*.expired"))                        # the next start tries again


async def test_an_unreachable_host_while_enrolling_again_is_retried_later(tmp_path, enrollments):
    _, outcome = enrollments
    old = write_identity(tmp_path / "node", -30)
    outcome["error"] = rpc_error(grpc.StatusCode.UNAVAILABLE, "Socket closed")
    agent = make_agent(tmp_path, "--enroll-token", "new-invite-token")
    with pytest.raises(grpc.aio.AioRpcError):
        await agent.enroll()
    assert (agent.dir / "node.crt").read_bytes() == old
    assert agent.state == "reconnecting" and "UNAVAILABLE" in agent.last_error


async def test_a_valid_certificate_keeps_its_identity(tmp_path, enrollments):
    calls, _ = enrollments
    old = write_identity(tmp_path / "node", 20)
    agent = make_agent(tmp_path, "--enroll-token", "new-invite-token")
    await agent.enroll()
    assert calls == [{"token": "new-invite-token", "had_crt": True}]     # the agent's own enroll: keeps it
    assert (agent.dir / "node.crt").read_bytes() == old and not list(agent.dir.glob("*.expired"))
    assert agent.state == "starting"


async def test_a_certificate_that_expires_while_running_stops_the_retries(tmp_path, enrollments):
    write_identity(tmp_path / "node", -1)                               # the laptop slept through its renewal
    agent = make_agent(tmp_path)
    with pytest.raises(IdentityExpired):
        await agent.session()

    async def expired_session():
        raise IdentityExpired(EXPIRED_MESSAGE)

    agent.session = expired_session
    agent.args.insecure_dev = True                                      # run() skips enroll; session() raises
    with pytest.raises(IdentityExpired):
        await asyncio.wait_for(agent.run(), 5)                          # not swallowed by the reconnect loop


async def test_the_status_page_shows_the_expired_state(tmp_path, enrollments, monkeypatch):
    write_identity(tmp_path / "node", -30)
    port, made = free_port(), []

    class Fake(FogAgent):
        def __init__(self, args, **kw):
            super().__init__(args, llm=NoLLM(), embedder=NoEmbedder())
            made.append(self)

    monkeypatch.setattr(fog_agent, "FogAgent", Fake)
    args = fog_parser().parse_args(["--name", "gharbi-llm", "--data-dir", str(tmp_path / "node"),
                                    "--status-host", "127.0.0.1", "--status-port", str(port)])
    main = asyncio.create_task(fog_agent._main(args))
    s: dict = {}
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
        for _ in range(100):
            await asyncio.sleep(0.05)
            try:
                s = (await client.get("/status")).json()
            except httpx.HTTPError:
                continue
            if s["state"] == "expired":
                break
    assert s["state"] == "expired" and s["last_error"] == EXPIRED_MESSAGE and s["cert_expires_in_h"] < -29
    assert not main.done()                                              # the page stays up so the owner can read why
    made[0].request_stop()
    await asyncio.wait_for(main, 5)
