"""Site integration against Azurite (Azure Storage emulator): queue inbox → job → signed status webhooks.
Needs `docker run -p 10000:10000 -p 10001:10001 mcr.microsoft.com/azure-storage/azurite` and the dev Postgres."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
import uuid

import pytest
import uvicorn
from fastapi import FastAPI, Request

from orchestrator.runtime import App
from orchestrator.settings import Settings
from tests.test_fog_flow import free_port
from tests.test_orchestrator_flow import TEST_DSN, FakeEmbedder, FakeLLM, cv_pdf, wait_done


def _azurite_up() -> bool:
    import socket

    try:
        with socket.create_connection(("127.0.0.1", 10001), timeout=1):
            return True
    except OSError:
        return False


# Without Azurite the Azure SDK retries for minutes: skip with a reason instead of hanging the suite.
pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(not _azurite_up(), reason="Azurite is not running on 127.0.0.1:10000/10001"),
]
AZURITE = (
    "DefaultEndpointsProtocol=http;AccountName=devstoreaccount1;"
    "AccountKey=Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw==;"
    "BlobEndpoint=http://127.0.0.1:10000/devstoreaccount1;QueueEndpoint=http://127.0.0.1:10001/devstoreaccount1;"
)
SECRET = "site-webhook-secret"


def site_verifies(header: str, raw: bytes) -> bool:
    """Independent re-implementation of pyfac/lib/resumes/signature.ts."""
    parts = dict(p.split("=", 1) for p in header.split(","))
    t = int(parts["t"])
    expected = hmac.new(SECRET.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    return abs(time.time() - t) <= 300 and hmac.compare_digest(expected, parts["v1"])


@pytest.fixture
async def site(app, tmp_path):
    await app.stop()
    received: list[dict] = []
    hook = FastAPI()

    @hook.post("/api/resumes/callback")
    async def callback(request: Request):
        raw = await request.body()
        received.append({"ok": site_verifies(request.headers["x-signature"], raw), "body": json.loads(raw)})
        return {}

    port = free_port()
    server = uvicorn.Server(uvicorn.Config(hook, host="127.0.0.1", port=port, log_level="warning"))
    serve = asyncio.create_task(server.serve())
    queue = f"q{uuid.uuid4().hex[:10]}"
    settings = Settings(
        mode="single",
        database_url=TEST_DSN,
        scan_mode="off",
        embed_model="fake-embed",
        sched_tick_ms=50,
        blob_backend="azure",
        azure_storage_connection_string=AZURITE,
        inbox_backend="azure_queue",
        inbox_queue=queue,
        inbox_poison_queue=queue + "-poison",
        inbox_poll_s=0.3,
        site_callback_url=f"http://127.0.0.1:{port}/api/resumes/callback",
        site_callback_secret=SECRET,
    )
    site_app = App(settings, app.pool, llm=FakeLLM(), embedder=FakeEmbedder())
    await site_app.start()
    from azure.storage.queue.aio import QueueClient

    q = QueueClient.from_connection_string(AZURITE, queue)
    for _ in range(50):
        try:
            await q.get_queue_properties()
            break
        except Exception:
            await asyncio.sleep(0.1)
    yield site_app, q, received
    await site_app.stop()
    await q.close()
    server.should_exit = True
    await serve


async def site_submit(app: App, q, user="user_123", job_id: uuid.UUID | None = None, upload=True) -> uuid.UUID:
    """What pyfac/app/api/resumes/me/route.ts does: blob first, then the message (base64 JSON). `upload=False` sends
    the message for a file that is no longer there (quarantine deletes files after a day)."""
    data = cv_pdf()
    job_id = job_id or uuid.uuid4()
    if upload:
        await app.blobs.put(f"quarantine/{job_id}.pdf", data)
    msg = {
        "v": 1,
        "type": "submit",
        "job_id": str(job_id),
        "source": "pyfac-site",
        "client_ref": user,
        "blob_key": f"quarantine/{job_id}.pdf",
        "content_type": "application/pdf",
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "priority": 5,
    }
    await q.send_message(base64.b64encode(json.dumps(msg).encode()).decode())
    return job_id


async def wait_for(cond, timeout=30):
    for _ in range(int(timeout * 10)):
        if await cond():
            return
        await asyncio.sleep(0.1)
    raise AssertionError("condition not met")


async def test_queue_submission_completes_with_signed_webhooks(site):
    app, q, received = site
    job_id = await site_submit(app, q)
    await wait_for(lambda: _job_exists(app, job_id))
    job = await wait_done(app, job_id)
    assert job["status"] == "completed", job
    await wait_for(lambda: _received(received, "ready"))
    statuses = [r["body"]["status"] for r in received if r["body"]["job_id"] == str(job_id)]
    assert statuses[0] == "processing" and statuses[-1] == "ready"
    assert all(r["ok"] for r in received), "every webhook verifies with the site's algorithm"
    assert received[0]["body"]["client_ref"] == "user_123"
    ready = next(r["body"] for r in received if r["body"]["status"] == "ready")
    assert (
        ready["prefill"]["first_name"] == "Jane" and ready["prefill"]["last_name"] == "Doe"
    ), "the ready event carries what the site needs to prefill the profile card"


async def test_duplicate_and_invalid_messages(site):
    app, q, _ = site
    job_id = await site_submit(app, q)
    await wait_for(lambda: _job_exists(app, job_id))
    msg = {
        "v": 1,
        "type": "submit",
        "job_id": str(job_id),
        "client_ref": "user_123",
        "blob_key": f"quarantine/{job_id}.pdf",
        "content_type": "application/pdf",
        "size_bytes": 10,
        "sha256": "x",
    }
    await q.send_message(base64.b64encode(json.dumps(msg).encode()).decode())  # redelivery of the same job
    await q.send_message("not json at all")
    await wait_for(lambda: _stat(app, "poison", 1))
    await wait_for(lambda: _stat(app, "duplicate", 1))
    async with app.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM jobs WHERE id=$1", job_id) == 1


async def test_erase_removes_everything(site):
    app, q, _ = site
    job_id = await site_submit(app, q)
    await wait_for(lambda: _job_exists(app, job_id))
    await wait_done(app, job_id)
    await q.send_message(
        base64.b64encode(json.dumps({"v": 1, "type": "erase", "job_id": str(job_id)}).encode()).decode()
    )
    await wait_for(lambda: _gone(app, job_id))
    async with app.pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM profiles WHERE job_id=$1", job_id) == 0
        assert await conn.fetchval("SELECT count(*) FROM embeddings WHERE job_id=$1", job_id) == 0


async def test_a_submission_whose_file_is_gone_fails_and_tells_the_site(site):
    """The orchestrator was offline longer than quarantine keeps files: the job fails with `upload_missing` and the
    site hears it, instead of the message ending in the poison queue with the student's status stuck."""
    app, q, received = site
    job_id = await site_submit(app, q, upload=False)
    await wait_for(lambda: _received(received, "failed"))
    event = next(r["body"] for r in received if r["body"]["job_id"] == str(job_id))
    assert event["status"] == "failed" and event["error_code"] == "upload_missing" and event["client_ref"] == "user_123"
    async with app.pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM jobs WHERE id=$1", job_id) == "failed"
    assert app.inbox.stats["poison"] == 0


async def test_a_valid_submission_that_keeps_failing_stays_queued(site):
    """The queue is the source of truth: a submission whose handling fails (here: as if Postgres were down) is never
    poisoned. It comes back after the visibility timeout and becomes a job once handling works again."""
    app, q, _ = site
    app.settings.inbox_visibility_s = 1
    real, failures = app.inbox.handle, []

    async def flaky(m):
        if len(failures) < app.settings.inbox_alert_dequeue + 2:  # more attempts than the old poison limit
            failures.append(m.job_id)
            raise ConnectionError("database unavailable")
        await real(m)

    app.inbox.handle = flaky
    job_id = await site_submit(app, q)
    await wait_for(lambda: _job_exists(app, job_id), timeout=60)
    assert len(failures) == app.settings.inbox_alert_dequeue + 2 and app.inbox.stats["poison"] == 0


async def test_an_erase_that_arrives_before_its_submit_drops_the_submission(site):
    """The student replaced a CV still waiting in the queue: the site's erase is handled first, and the old submit,
    picked up later, must not create a job for the withdrawn CV."""
    app, q, received = site
    job_id = uuid.uuid4()
    await q.send_message(
        base64.b64encode(json.dumps({"v": 1, "type": "erase", "job_id": str(job_id)}).encode()).decode()
    )
    await wait_for(lambda: _stat(app, "erased", 1))
    await site_submit(app, q, job_id=job_id)
    await wait_for(lambda: _stat(app, "erased", 2))
    assert not await _job_exists(app, job_id)
    assert not await app.blobs.exists(f"quarantine/{job_id}.pdf"), "the withdrawn file is deleted too"
    assert not [r for r in received if r["body"]["job_id"] == str(job_id)]


async def _job_exists(app, job_id):
    async with app.pool.acquire() as conn:
        return bool(await conn.fetchval("SELECT 1 FROM jobs WHERE id=$1", job_id))


async def _gone(app, job_id):
    return not await _job_exists(app, job_id)


async def _received(received, status):
    return any(r["body"]["status"] == status for r in received)


async def _stat(app, key, n):
    return app.inbox.stats[key] >= n


async def test_held_messages_keep_the_queue_non_empty_until_the_job_settles(site):
    """Scale to zero: the queue length is "work in flight", so the message stays (invisible) until its job is done."""
    app, q, _ = site
    app.settings.inbox_hold_until_settled = True
    app.settings.inbox_visibility_s = 3
    fast = app.llm.structured

    async def slow(**kw):  # a job that takes a few seconds, like a real one
        await asyncio.sleep(0.5)
        return await fast(**kw)

    app.llm.structured = slow
    job_id = await site_submit(app, q)
    await wait_for(lambda: _held(app, job_id))
    assert (await q.get_queue_properties()).approximate_message_count == 1, "held while the job runs"
    job = await wait_done(app, job_id)
    assert job["status"] == "completed"
    await wait_for(lambda: _stat(app, "released", 1))
    assert job_id not in app.inbox.held
    await wait_for(lambda: _queue_empty(q))


async def _queue_empty(q) -> bool:
    return (await q.get_queue_properties()).approximate_message_count == 0


async def _held(app, job_id) -> bool:
    return job_id in app.inbox.held
