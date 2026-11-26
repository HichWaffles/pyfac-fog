"""Fog mode end to end over real gRPC with mutual TLS: enrollment, Session stream, signed Assigns, FetchSource,
signed Results, QoS bookkeeping, failure retry on another node, and revocation. Fake models, real everything else."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import socket
import uuid

import pytest

from node.agent import Agent, NodeRefused, parser
from orchestrator.gateway import start_grpc
from orchestrator.pki import PKI
from orchestrator.runtime import App
from orchestrator.settings import Settings
from tests.test_orchestrator_flow import TEST_DSN, FakeEmbedder, FakeLLM, cv_pdf, submit, wait_done

pytestmark = pytest.mark.postgres


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
async def fog(tmp_path, app):  # `app` fixture prepares a fresh test DB + ontology; we rebuild it in fog mode
    await app.stop()
    port, enroll_port = free_port(), free_port()
    settings = Settings(
        mode="fog",
        database_url=TEST_DSN,
        blob_dir=str(tmp_path / "blobs"),
        scan_mode="off",
        embed_model="fake-embed",
        sched_tick_ms=50,
        grpc_host="127.0.0.1",
        grpc_port=port,
        grpc_enroll_port=enroll_port,
        pki_dir=str(tmp_path / "pki"),
        local_allowed_in_fog=False,
        heartbeat_interval_s=1,
        ack_timeout_s=5,
        hedge_min_s=1.0,
        no_node_fallback_s=1.0,
    )
    fog_app = App(settings, app.pool, llm=None, embedder=None, pki=PKI(settings.pki_dir, "localhost"))
    await fog_app.start()
    servers = await start_grpc(fog_app)
    agents, tasks = [], []

    async def add_node(name: str, *extra: str, llm=None):
        token = uuid.uuid4().hex
        async with app.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO enrollment_tokens(id, token_hash, trust_tier, region, display_name, created_by,
                expires_at) VALUES($1,$2,'trusted','tn',$3,'test',$4)""",
                uuid.uuid4(),
                hashlib.sha256(token.encode()).digest(),
                name,
                dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
            )
        args = parser().parse_args(
            [
                "--name",
                name,
                "--data-dir",
                str(tmp_path / name),
                "--orchestrator",
                "127.0.0.1",
                "--port",
                str(port),
                "--enroll-port",
                str(enroll_port),
                "--enroll-token",
                token,
                "--ca",
                str(tmp_path / "pki" / "ca.crt"),
                "--max-concurrency",
                "2",
                *extra,
            ]
        )
        agent = Agent(args, llm=llm or FakeLLM(), embedder=FakeEmbedder())
        agents.append(agent)
        tasks.append(asyncio.create_task(agent.run()))
        for _ in range(100):
            if any(n.view.capabilities.get("llm", {}) and n.status == "active" for n in fog_app.nodes.values()) and len(
                fog_app.nodes
            ) >= len(agents):
                break
            await asyncio.sleep(0.05)
        return agent

    yield fog_app, add_node, agents, tasks
    for t in tasks:
        t.cancel()
    await fog_app.stop()
    for s in servers:
        await s.stop(0)


async def test_fog_job_runs_on_enrolled_nodes_with_signatures(fog):
    app, add_node, agents, _ = fog
    await add_node("laptop-a")
    await add_node("laptop-b")
    job_id = await submit(app, cv_pdf())
    job = await wait_done(app, job_id)
    assert job["status"] == "completed", (job["error_code"], job["error_detail"])
    async with app.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT t.type, a.executor, n.display_name FROM task_attempts a JOIN tasks t ON t.id=a.task_id
            LEFT JOIN nodes n ON n.id=a.node_id WHERE t.job_id=$1 AND a.outcome='succeeded'""",
            job_id,
        )
        enrolled = await conn.fetchval("SELECT count(*) FROM nodes WHERE cert_sha256 IS NOT NULL")
    dispatched = [r for r in rows if r["executor"] == "node"]
    assert enrolled == 2
    assert {r["type"] for r in dispatched} >= {
        "ingest",
        "extract.experience",
        "embed.segment",
        "merge",
        "summarize.profile",
    }
    assert all(r["executor"] == "internal" for r in rows if r["type"] in ("scan", "link_prepare", "persist"))
    async with app.pool.acquire() as conn:
        # On a loaded machine a lease can expire while the agent is still working: it finishes (counts as done) but
        # the attempt is a timeout (or a cancelled hedge) and the task ran again elsewhere.
        late = await conn.fetchval(
            """SELECT count(*) FROM task_attempts a JOIN tasks t ON t.id=a.task_id
            WHERE t.job_id=$1 AND a.executor='node' AND a.outcome IN ('timeout','cancelled')""",
            job_id,
        )
    assert sum(a.stats["done"] for a in agents) == len(dispatched) + late
    assert app.decisions, "every dispatch is recorded with its score breakdown"


class FailingLLM(FakeLLM):
    async def structured(self, **kw):
        from core.llm.base import ModelUnavailable

        raise ModelUnavailable("broken GPU")


async def test_failed_attempts_move_to_another_node(fog):
    app, add_node, _, _ = fog
    await add_node("broken", llm=FailingLLM())
    await add_node("healthy")
    job_id = await submit(app, cv_pdf())
    job = await wait_done(app, job_id)
    assert job["status"] == "completed"
    async with app.pool.acquire() as conn:
        failed_on_broken = await conn.fetchval("""SELECT count(*) FROM task_attempts a JOIN nodes n ON n.id=a.node_id
            WHERE n.display_name='broken' AND a.outcome='failed'""")
    broken = next(
        n for n in app.nodes.values() if n.view.id and any(s.consecutive_failures for s in n.view.stats.values())
    )
    assert failed_on_broken >= 1 and broken is not None


async def test_revoked_node_is_cut_off(fog):
    app, add_node, agents, tasks = fog
    await add_node("stolen")
    node_id = next(iter(app.nodes))
    async with app.pool.acquire() as conn:
        await conn.execute("UPDATE nodes SET status='revoked' WHERE id=$1", uuid.UUID(node_id))
    app.nodes[node_id].queue.put_nowait(("abort", None))  # what POST /admin/nodes/{id}/revoke does
    # The agent tries to reconnect; the gateway's registry check refuses it, and the agent shuts itself down.
    with pytest.raises(NodeRefused, match="PERMISSION_DENIED revoked"):
        await asyncio.wait_for(tasks[0], timeout=15)


async def test_certificate_is_renewed_and_node_keeps_working(fog):
    from cryptography import x509

    from orchestrator.pki import fingerprint

    app, add_node, agents, _ = fog
    agent = await add_node("renewer")
    enrolled = fingerprint(x509.load_pem_x509_certificate((agent.dir / "node.crt").read_bytes()))
    # A threshold above the 24 h lifetime makes the certificate "about to expire"; the agent's own guard
    # (at most one renewal per 10 minutes) must stop it from renewing again on the next reconnect.
    agent.args.renew_below_h = 48
    node_id = next(n for n, live in app.nodes.items() if live.status == "active")
    app.nodes[node_id].queue.put_nowait(("abort", None))  # drop the session: the agent reconnects and renews
    for _ in range(100):
        renewed = fingerprint(x509.load_pem_x509_certificate((agent.dir / "node.crt").read_bytes()))
        if renewed != enrolled:
            break
        await asyncio.sleep(0.1)
    assert renewed != enrolled, "the agent renewed its certificate with a new key"
    job_id = await submit(app, cv_pdf())
    job = await wait_done(app, job_id)
    assert job["status"] == "completed", "the node works with its renewed certificate"
    async with app.pool.acquire() as conn:
        registered = bytes(await conn.fetchval("SELECT cert_sha256 FROM nodes WHERE display_name='renewer'"))
    assert registered == renewed, "the registry holds the renewed certificate"


class SlowLLM(FakeLLM):
    async def structured(self, **kw):
        await asyncio.sleep(3)
        return await super().structured(**kw)


async def test_stopping_node_hands_work_back(fog):
    """docker stop sends SIGTERM: the agent hands its attempts back ('released'), which costs no retry and no
    QoS blame, and the job finishes on another node."""
    app, add_node, agents, tasks = fog
    app.settings.hedge_types = ""  # a hedge could win before the stop; not tested here
    leaving = await add_node("leaving", llm=SlowLLM())
    job_id = await submit(app, cv_pdf())
    for _ in range(200):
        if leaving.running:
            break
        await asyncio.sleep(0.05)
    assert leaving.running, "the leaving node got work"
    leaving.request_stop()  # mid-attempt (each model call takes 3 s)
    await asyncio.wait_for(tasks[0], timeout=10)  # the agent exits by itself
    await add_node("staying")
    job = await wait_done(app, job_id)
    assert job["status"] == "completed", (job["error_code"], job["error_detail"])
    async with app.pool.acquire() as conn:
        released = await conn.fetch(
            """SELECT t.fog_attempts, a.outcome FROM task_attempts a JOIN tasks t ON t.id=a.task_id
            WHERE t.job_id=$1 AND a.error_code='released'""",
            job_id,
        )
        leaving_id = str(await conn.fetchval("SELECT id FROM nodes WHERE display_name='leaving'"))
    assert released and all(r["outcome"] == "cancelled" for r in released)
    async with app.pool.acquire() as conn:
        history = [
            dict(r)
            for r in await conn.fetch("""SELECT t.type, t.fog_attempts, a.outcome, a.error_code, n.display_name
            FROM task_attempts a JOIN tasks t ON t.id=a.task_id LEFT JOIN nodes n ON n.id=a.node_id
            WHERE t.id IN (SELECT task_id FROM task_attempts WHERE error_code='released') ORDER BY a.assigned_at""")
        ]
    assert all(r["fog_attempts"] == 1 for r in released), f"the handed-back attempt used up a retry: {history}"
    assert not any(st.consecutive_failures for st in app.nodes[leaving_id].view.stats.values()), "no QoS blame"


class StuckLLM(FakeLLM):
    """A laptop whose model hangs on the split: the job would wait for its lease or exec deadline."""

    async def structured(self, **kw):
        if kw["schema"].__name__ == "SplitLabelsLLM":
            await asyncio.sleep(30)
        return await super().structured(**kw)


async def test_slow_ingest_is_hedged_on_another_node(fog):
    app, add_node, agents, _ = fog
    stuck = await add_node("stuck", llm=StuckLLM())
    job_id = await submit(app, cv_pdf())
    for _ in range(200):
        if stuck.running:
            break
        await asyncio.sleep(0.05)
    assert stuck.running, "the stuck node took the ingest"
    await add_node("quick")
    job = await wait_done(app, job_id, timeout=30)
    assert job["status"] == "completed", (job["error_code"], job["error_detail"])
    async with app.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT a.purpose, a.outcome, n.display_name, t.fog_attempts FROM task_attempts a
            JOIN tasks t ON t.id=a.task_id JOIN nodes n ON n.id=a.node_id WHERE t.job_id=$1 AND t.type='ingest'
            ORDER BY a.assigned_at""",
            job_id,
        )
    assert [(r["purpose"], r["outcome"], r["display_name"]) for r in rows] == [
        ("primary", "superseded", "stuck"),
        ("hedge", "succeeded", "quick"),
    ]
    assert rows[0]["fog_attempts"] == 1, "a hedge uses up no retry"
    assert not stuck.running, "the superseded attempt was cancelled on the stuck node"


class FlakyOnceLLM(FakeLLM):
    """Fails the first summary, then works: a one-off hiccup on the only laptop."""

    async def structured(self, **kw):
        if kw["schema"].__name__ == "SummaryLLM" and not getattr(self, "failed", False):
            self.failed = True
            from core.llm.base import ModelUnavailable

            raise ModelUnavailable("GPU hiccup")
        return await super().structured(**kw)


async def test_lone_node_retries_after_a_failure(fog):
    """The failed attempt excludes the node, but it is the only one: the task goes back to it instead of
    waiting for the job deadline."""
    app, add_node, _, _ = fog
    await add_node("alone", llm=FlakyOnceLLM())
    job_id = await submit(app, cv_pdf())
    job = await wait_done(app, job_id, timeout=40)
    assert job["status"] == "completed", (job["error_code"], job["error_detail"])
    async with app.pool.acquire() as conn:
        outcomes = [
            r["outcome"]
            for r in await conn.fetch(
                """SELECT a.outcome FROM task_attempts a JOIN tasks t
            ON t.id=a.task_id WHERE t.job_id=$1 AND t.type LIKE 'summarize.%' ORDER BY a.assigned_at""",
                job_id,
            )
        ]
    assert outcomes.count("failed") == 1 and outcomes.count("succeeded") == 3
