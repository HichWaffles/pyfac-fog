"""The laptop's control surface without an orchestrator: status, pause/resume (kept across restarts), and who may
reach it. Fake models; nothing connects anywhere."""
from __future__ import annotations

import socket

import httpx
import pytest

from pyfac_fog.agent import FogAgent, fog_parser
from pyfac_fog.control import serve


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class NoLLM:
    model = "fake"
    context_tokens = 4096


class NoEmbedder:
    model_id = "fake-embed"
    dim = 256


def make_agent(tmp_path, *extra: str) -> FogAgent:
    args = fog_parser().parse_args(["--name", "hich-llm", "--data-dir", str(tmp_path / "node"), *extra])
    return FogAgent(args, llm=NoLLM(), embedder=NoEmbedder())


@pytest.fixture
async def surface(tmp_path, monkeypatch):
    monkeypatch.setenv("STATUS_PEERS", "7801,7802")
    agent = make_agent(tmp_path, "--simulate-battery", "24")
    port = free_port()
    server = await serve(agent, "127.0.0.1", port)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
        yield agent, client, port
    server.close()


async def test_status_describes_the_worker(surface):
    agent, client, _ = surface
    s = (await client.get("/status")).json()
    assert s["name"] == "hich-llm" and s["role"] == "llm" and s["state"] == "starting"
    assert s["paused"] is False and s["running"] == [] and s["done"] == 0
    assert s["battery"] == {"level": 24, "charging": False} and s["min_battery"] == 30
    assert s["peers"] == [7801, 7802]


async def test_page_is_served(surface):
    _, client, _ = surface
    r = await client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "Pause" in r.text and "Content-Security-Policy" in r.headers


async def test_pause_and_resume_are_kept_across_restarts(surface, tmp_path):
    agent, client, _ = surface
    r = await client.post("/pause", headers={"X-Fog": "1"})
    assert r.json()["paused"] is True and r.json()["paused_by"] == "laptop"
    assert agent._heartbeat_message().heartbeat.free_slots == 0
    assert agent._heartbeat_message().heartbeat.paused is True
    again = make_agent(tmp_path)                                  # the container restarts
    assert again.paused and again.status()["paused_by"] == "laptop"
    r = await client.post("/resume", headers={"X-Fog": "1"})
    assert r.json()["paused"] is False
    assert agent._heartbeat_message().heartbeat.free_slots == 1
    assert not make_agent(tmp_path).paused


async def test_drain_from_the_orchestrator_is_told_apart(surface):
    agent, client, _ = surface
    agent.paused = True                                          # what a Drain message does
    assert (await client.get("/status")).json()["paused_by"] == "orchestrator"


async def test_controls_need_the_header_and_post(surface):
    agent, client, _ = surface
    assert (await client.post("/pause")).status_code == 403
    assert (await client.get("/pause")).status_code == 405
    assert agent.paused is False


async def test_only_local_hosts_and_pages(surface):
    agent, client, port = surface
    # DNS rebinding: a page on evil.example resolving to 127.0.0.1 still says Host: evil.example.
    assert (await client.get("/status", headers={"Host": f"evil.example:{port}"})).status_code == 403
    # Another site's page can't drive it, even if the browser sent the request.
    r = await client.post("/pause", headers={"X-Fog": "1", "Origin": "https://evil.example"})
    assert r.status_code == 403 and agent.paused is False
    # The status page of the laptop's other worker (another localhost port) can.
    r = await client.options("/pause", headers={"Origin": "http://127.0.0.1:7802"})
    assert r.status_code == 204 and r.headers["access-control-allow-origin"] == "http://127.0.0.1:7802"
    r = await client.post("/pause", headers={"X-Fog": "1", "Origin": "http://localhost:7802"})
    assert r.status_code == 200 and agent.paused is True


async def test_embedding_worker_reports_its_role(tmp_path):
    agent = make_agent(tmp_path, "--task-types", "embed.*,link_embed")
    s = agent.status()
    assert s["role"] == "embed" and s["model"] is None and s["embed_model"] == "qwen3-embedding:0.6b"


def test_the_worker_declares_its_hardware_and_model_builds(tmp_path, monkeypatch):
    for k, v in {"FOG_GPU_VENDOR": "nvidia", "FOG_GPU_NAME": "RTX 3050 Laptop GPU", "FOG_GPU_MB": "4096",
                 "FOG_CPU_CORES": "16", "FOG_RAM_MB": "15800", "FOG_OS": "Windows 11"}.items():
        monkeypatch.setenv(k, v)
    agent = make_agent(tmp_path, "--task-types", "ingest,segment,extract.*", "--model", "qwen3:4b")
    agent.builds = {"qwen3:4b": {"quantization": "Q4_K_M", "digest": "sha256:359d7dd4bcda"}}
    caps = agent.capabilities()
    assert caps["hardware"] == {"gpu": {"vendor": "nvidia", "name": "RTX 3050 Laptop GPU", "vram_mb": 4096},
                                "cpu_cores": 16, "ram_mb": 15800, "os": "Windows 11"}
    assert caps["llm"]["quantization"] == "Q4_K_M" and caps["llm"]["model"] == "qwen3:4b"
    assert agent.status()["build"]["quantization"] == "Q4_K_M"


def test_heartbeats_carry_the_laptops_own_load(tmp_path):
    agent = make_agent(tmp_path)
    agent._util = (0.85, 0.6)
    hb = agent._heartbeat_message().heartbeat
    assert round(hb.util.cpu, 2) == 0.85 and round(hb.util.ram, 2) == 0.6
