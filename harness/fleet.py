"""A fog on one machine: the real orchestrator (in fog mode, real gRPC and mutual TLS, real Postgres) and simulated
laptops, each a FogAgent with its own identity, status page and behaviour. Models are resume_extractor's test fakes,
so no Ollama is needed; what's under test is the fog: who gets which task, and what happens when laptops are slow,
flaky, unplugged, paused, stopped or drop off the network.

Needs this repo's venv (host\host.ps1 setup) and the dev Postgres on 127.0.0.1:55432
(docker compose -f extractor/docker-compose.dev.yml up -d postgres). PYFAC_EXTRACTOR=path uses another extractor.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import os
import socket
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

EXTRACTOR = Path(
    os.environ.get("PYFAC_EXTRACTOR")
    or Path(__file__).resolve().parents[1] / "extractor"
)
if str(EXTRACTOR) not in sys.path:
    sys.path.insert(0, str(EXTRACTOR))

import asyncpg  # noqa: E402
import httpx  # noqa: E402
import pymupdf  # noqa: E402
from orchestrator.db import create_pool  # noqa: E402
from orchestrator.gateway import start_grpc  # noqa: E402
from orchestrator.ontology import build_index, import_custom  # noqa: E402
from orchestrator.pki import PKI  # noqa: E402
from orchestrator.runtime import App  # noqa: E402
from orchestrator.settings import Settings  # noqa: E402
from tests.test_orchestrator_flow import FakeEmbedder, FakeLLM, submit  # noqa: E402

from pyfac_fog.agent import FogAgent, fog_parser  # noqa: E402
from pyfac_fog.control import serve  # noqa: E402
from pyfac_fog import planner  # noqa: E402

PG = os.environ.get("HARNESS_PG", "postgresql://resume:resume@127.0.0.1:55432")
DB = os.environ.get("HARNESS_DB", "pyfac_fog_harness")
assert DB.replace("_", "").isalnum(), "HARNESS_DB: letters, digits and _ only"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def cv_pdf(i: int) -> bytes:
    """A small CV the fake models understand; each one different, so no two jobs share a file."""
    doc = pymupdf.open()
    page = doc.new_page()
    lines = [
        "Jane Doe",
        f"jane.doe{i}@example.com",
        "Experience",
        "Backend developer at Acme 2021 - 2023",
        "Built services with FastAPI and PostgreSQL",
        "Skills",
        "Python, Docker, FastAPI",
    ]
    for n, line in enumerate(lines):
        page.insert_text((72, 72 + 20 * n), line)
    data = doc.tobytes()
    doc.close()
    return data


@dataclass
class Laptop:
    """A simulated laptop: its name and how it behaves (resume_extractor's --simulate-* flags)."""

    name: str
    latency_ms: int = (
        400  # every task takes about this long (fake models answer instantly)
    )
    failure_rate: float = 0.0  # share of tasks that fail with model_error
    battery: float | None = None  # unplugged at this level (None: on mains)
    concurrency: int = 2


@dataclass
class Running:
    laptop: Laptop
    agent: FogAgent
    task: asyncio.Task
    status_port: int
    server: asyncio.base_events.Server
    events: list = field(default_factory=list)


class Fleet:
    def __init__(self, workdir: Path, *, fog_planner: bool | None = None):
        self.dir = workdir
        # The fog's planner (pyfac_fog/planner.py), as the host runs it; FOG_PLANNER=off for the extractor's own.
        self.fog_planner = (os.environ.get("FOG_PLANNER", "on") != "off") if fog_planner is None else fog_planner
        self.pool = None
        self.app: App | None = None
        self.servers: list = []
        self.laptops: dict[str, Running] = {}
        self.log: list[tuple[float, str]] = []
        self.t0 = time.time()

    def note(self, text: str) -> None:
        self.log.append((time.time() - self.t0, text))

    async def __aenter__(self) -> "Fleet":
        admin = await asyncpg.connect(f"{PG}/postgres")
        await admin.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
        await admin.execute(f"CREATE DATABASE {DB}")
        await admin.close()
        dsn = f"{PG}/{DB}"
        self.pool = await create_pool(dsn)
        await import_custom(
            self.pool, EXTRACTOR / "data" / "ontology" / "it_skills.json"
        )
        await build_index(self.pool, FakeEmbedder())
        self.port, self.enroll_port = free_port(), free_port()
        settings = Settings(
            mode="fog",
            database_url=dsn,
            blob_dir=str(self.dir / "blobs"),
            scan_mode="off",
            embed_model="fake-embed",
            sched_tick_ms=50,
            grpc_host="127.0.0.1",
            grpc_port=self.port,
            grpc_enroll_port=self.enroll_port,
            pki_dir=str(self.dir / "pki"),
            local_allowed_in_fog=False,
            heartbeat_interval_s=1,
            ack_timeout_s=5,
            hedge_min_s=2.0,
            no_node_fallback_s=30.0,
        )
        self.app = App(
            settings,
            self.pool,
            llm=None,
            embedder=None,
            pki=PKI(settings.pki_dir, "localhost"),
        )
        planner.install() if self.fog_planner else planner.uninstall()
        await self.app.start()
        self.servers = await start_grpc(self.app)
        self.t0 = time.time()
        return self

    async def __aexit__(self, *exc) -> None:
        for r in self.laptops.values():
            r.task.cancel()
            r.server.close()
        if self.app:
            await self.app.stop()
        for s in self.servers:
            await s.stop(0)
        if self.pool:
            await self.pool.close()

    # ── laptops ──────────────────────────────────────────────────────────────────────────────────────────
    async def _token(self, name: str) -> str:
        token = uuid.uuid4().hex
        async with self.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO enrollment_tokens(id, token_hash, trust_tier, region, display_name,
                created_by, expires_at) VALUES($1,$2,'trusted','tn',$3,'harness',$4)""",
                uuid.uuid4(),
                hashlib.sha256(token.encode()).digest(),
                name,
                dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1),
            )
        return token

    async def add(self, laptop: Laptop, *, rejoin: bool = False) -> Running:
        argv = [
            "--name",
            laptop.name,
            "--data-dir",
            str(self.dir / laptop.name),
            "--orchestrator",
            "127.0.0.1",
            "--port",
            str(self.port),
            "--enroll-port",
            str(self.enroll_port),
            "--ca",
            str(self.dir / "pki" / "ca.crt"),
            "--max-concurrency",
            str(laptop.concurrency),
            "--simulate-latency-ms",
            str(laptop.latency_ms),
            "--simulate-failure-rate",
            str(laptop.failure_rate),
        ]
        if not rejoin:
            argv += ["--enroll-token", await self._token(laptop.name)]
        if laptop.battery is not None:
            argv += ["--simulate-battery", str(laptop.battery)]
        args = fog_parser().parse_args(argv)
        agent = FogAgent(args, llm=FakeLLM(), embedder=FakeEmbedder())
        port = free_port()
        server = await serve(agent, "127.0.0.1", port)
        running = Running(laptop, agent, asyncio.create_task(agent.run()), port, server)
        self.laptops[laptop.name] = running
        for _ in range(200):
            if agent.state == "connected":
                break
            await asyncio.sleep(0.05)
        self.note(f"{laptop.name} {'rejoined' if rejoin else 'joined'} ({agent.state})")
        return running

    async def control(self, name: str, action: str) -> dict:
        """Pause or resume through the laptop's own status page, as its owner would."""
        r = self.laptops[name]
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"http://127.0.0.1:{r.status_port}/{action}", headers={"X-Fog": "1"}
            )
        resp.raise_for_status()
        self.note(f"{name}: owner pressed {action}")
        return resp.json()

    async def status(self, name: str) -> dict:
        r = self.laptops[name]
        async with httpx.AsyncClient() as client:
            return (await client.get(f"http://127.0.0.1:{r.status_port}/status")).json()

    async def drop(self, name: str) -> None:
        """The laptop vanishes (lid closed, Wi-Fi gone): no goodbye, its connection just ends."""
        r = self.laptops[name]
        r.task.cancel()
        r.server.close()
        self.note(f"{name} dropped off the network")

    async def stop(self, name: str) -> None:
        """docker stop: the worker hands its running tasks back and leaves."""
        r = self.laptops[name]
        r.agent.request_stop()
        self.note(f"{name} stopped (docker stop)")

    # ── jobs ─────────────────────────────────────────────────────────────────────────────────────────────
    async def submit(self, count: int) -> list[uuid.UUID]:
        jobs = [await submit(self.app, cv_pdf(i)) for i in range(count)]
        self.note(f"{count} CVs submitted")
        return jobs

    async def wait(
        self, jobs: list[uuid.UUID], timeout: float = 120
    ) -> dict[uuid.UUID, str]:
        deadline = time.time() + timeout
        while True:
            async with self.pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT id, status FROM jobs WHERE id = ANY($1)", jobs
                )
            states = {r["id"]: r["status"] for r in rows}
            if (
                all(s in ("completed", "failed", "stalled") for s in states.values())
                or time.time() > deadline
            ):
                self.note(
                    "all jobs settled"
                    if time.time() <= deadline
                    else "timed out waiting for jobs"
                )
                return states
            await asyncio.sleep(0.2)

    async def attempts(self, jobs: list[uuid.UUID]) -> list[dict]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT coalesce(n.display_name, a.executor) AS who, t.type, a.purpose, a.outcome, a.error_code,
                       extract(epoch FROM a.assigned_at) AS assigned, a.duration_ms
                FROM task_attempts a JOIN tasks t ON t.id = a.task_id LEFT JOIN nodes n ON n.id = a.node_id
                WHERE t.job_id = ANY($1) ORDER BY a.assigned_at""",
                jobs,
            )
        return [{**dict(r), "assigned": float(r["assigned"]) - self.t0} for r in rows]

    async def job_seconds(self, jobs: list[uuid.UUID]) -> list[float]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT extract(epoch FROM (completed_at - created_at)) AS s FROM jobs
                WHERE id = ANY($1) AND completed_at IS NOT NULL""",
                jobs,
            )
        return sorted(float(r["s"]) for r in rows)
