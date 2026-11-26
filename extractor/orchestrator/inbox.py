"""Submission inbox (spec 01 §16.0): drains the Azure Storage Queue the pyfac site writes to, so CVs submitted
while the orchestrator is down are processed when it comes back. At-least-once delivery: jobs are created
idempotently by job_id. The queue is the source of truth and nothing in it expires: a valid submission stays
queued until it becomes a job, however long the orchestrator, Postgres or storage are down. Only a message that can
never be processed (unreadable, or breaking the submission rules) moves to the poison queue, which never expires
either, for a person to read."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import logging
import uuid

from pydantic import BaseModel, Field, ValidationError

from core.text.file_type import DOCX_MIME, PDF_MIME
from orchestrator import skill_links

log = logging.getLogger("inbox")


SETTLED = ("completed", "failed", "cancelled", "stalled")


class SubmitMessage(BaseModel):
    v: int = 1
    type: str
    job_id: uuid.UUID
    source: str = "pyfac-site"
    client_ref: str | None = None
    blob_key: str = Field("", pattern=r"^(quarantine/[0-9a-f-]+\.(pdf|docx))?$")
    content_type: str = ""
    size_bytes: int = 0
    sha256: str = ""
    priority: int = 5


def _decode(text: str) -> dict:
    try:
        return json.loads(base64.b64decode(text, validate=True))
    except (ValueError, json.JSONDecodeError):
        return json.loads(text)  # tolerate un-encoded messages


class Inbox:
    def __init__(self, app):
        from azure.storage.queue.aio import QueueClient

        s = app.settings
        self.app = app
        if s.azure_storage_connection_string:
            self.queue = QueueClient.from_connection_string(s.azure_storage_connection_string, s.inbox_queue)
            self.poison = QueueClient.from_connection_string(s.azure_storage_connection_string, s.inbox_poison_queue)
        else:
            from azure.identity.aio import DefaultAzureCredential

            cred = DefaultAzureCredential()
            self.queue = QueueClient(s.queue_account_url, s.inbox_queue, credential=cred)
            self.poison = QueueClient(s.queue_account_url, s.inbox_poison_queue, credential=cred)
        self.stats = {"created": 0, "failed": 0, "duplicate": 0, "erased": 0, "poison": 0, "held": 0, "released": 0}
        # INBOX_HOLD_UNTIL_SETTLED: job_id -> (message id, latest pop receipt) of the messages kept until the job settles.
        self.held: dict[uuid.UUID, tuple[str, str]] = {}
        # Work that is not a job (a skill-links run) held by a token: unsettled while the token is here (hold_while).
        self.awake: set[uuid.UUID] = set()

    async def close(self) -> None:
        await self.queue.close()
        await self.poison.close()

    async def run(self) -> None:
        from azure.core.exceptions import ResourceExistsError

        for q in (self.queue, self.poison):
            try:
                await q.create_queue()
            except ResourceExistsError:
                pass
            except Exception as exc:
                # On Azure the queues come from infra/setup-storage.sh and the app's roles only cover their messages,
                # so creating one is refused (403). Never fatal: the loop below retries until the queue can be read.
                log.info(
                    "inbox: queue %s not created (%s); using it as it is",
                    q.queue_name,
                    getattr(exc, "status_code", None) or type(exc).__name__,
                )
        last_renewal = 0.0
        while True:
            try:
                await self.drain_once()
            except Exception:
                log.exception("inbox drain failed")
            # Held messages are renewed well before their invisibility runs out, and released once their job settles.
            if (
                self.held
                and asyncio.get_running_loop().time() - last_renewal >= self.app.settings.inbox_visibility_s / 3
            ):
                try:
                    await self.renew_held()
                except Exception:
                    log.exception("inbox renewal failed")
                last_renewal = asyncio.get_running_loop().time()
            await asyncio.sleep(self.app.settings.inbox_poll_s)

    async def drain_once(self) -> int:
        s = self.app.settings
        handled = 0
        async for msg in self.queue.receive_messages(
            messages_per_page=32, visibility_timeout=s.inbox_visibility_s, max_messages=32
        ):
            handled += 1
            try:
                body = SubmitMessage.model_validate(_decode(msg.content))
                await self.handle(body)
            except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                await self._to_poison(msg, f"invalid message: {str(exc)[:200]}")
                continue
            except Exception:
                # Postgres or storage unavailable, or a bug: the message stays and comes back after the visibility
                # timeout. A valid submission is never dropped or poisoned for failing; repeated failures are logged
                # as errors so someone looks.
                level = logging.ERROR if msg.dequeue_count >= s.inbox_alert_dequeue else logging.WARNING
                log.log(level, "inbox message failed (attempt %d); it stays queued", msg.dequeue_count, exc_info=True)
                continue
            # Only after the job row is committed; with INBOX_HOLD_UNTIL_SETTLED, only once the job has settled.
            if (
                s.inbox_hold_until_settled
                and body.type in ("submit", "resume")
                and not await self._settled(body.job_id)
            ):
                await self._hold(body.job_id, msg.id, msg.pop_receipt)
            else:
                await self.queue.delete_message(msg)
        return handled

    async def _settled(self, job_id: uuid.UUID) -> bool:
        if job_id in self.awake:
            return False
        async with self.app.pool.acquire() as conn:
            status = await conn.fetchval("SELECT status FROM jobs WHERE id=$1", job_id)
        return status is None or status in SETTLED

    async def _hold(self, job_id: uuid.UUID, message_id: str, pop_receipt: str) -> None:
        old = self.held.get(job_id)
        if old and old[0] != message_id:
            # A second message for the same job (a redelivery, or a "resume"): one is enough to hold it.
            await self.queue.delete_message(message_id, pop_receipt)
            return
        self.held[job_id] = (message_id, pop_receipt)
        self.stats["held"] += 1

    async def renew_held(self) -> None:
        """Each held message: deleted if its job has settled, else kept invisible for another INBOX_VISIBILITY_S."""
        from azure.core.exceptions import ResourceNotFoundError

        s = self.app.settings
        for job_id, (message_id, receipt) in list(self.held.items()):
            try:
                if await self._settled(job_id):
                    await self.queue.delete_message(message_id, receipt)
                    del self.held[job_id]
                    self.stats["released"] += 1
                else:
                    updated = await self.queue.update_message(
                        message_id, receipt, visibility_timeout=s.inbox_visibility_s
                    )
                    self.held[job_id] = (message_id, updated.pop_receipt)
            except ResourceNotFoundError:
                # The receipt went stale (the message became visible and someone received it): forget it here; it is
                # held again when it is received.
                del self.held[job_id]

    async def enqueue_resume(self, job_id: uuid.UUID) -> None:
        """A message that holds a resumed job (a stalled job retried from the admin app) until it settles, so a
        scaled-to-zero app stays up to finish it."""
        await self.queue.send_message(
            base64.b64encode(json.dumps({"v": 1, "type": "resume", "job_id": str(job_id)}).encode()).decode()
        )

    async def hold_while(self, work):
        """Awaits `work` (a coroutine that is not a job, e.g. a skill-links run) with a message held until it ends, so a
        scaled-to-zero app stays up to finish it. A restart forgets the token: its message is then released."""
        token = uuid.uuid4()
        self.awake.add(token)
        try:
            try:
                await self.enqueue_resume(token)
            except Exception:  # the work runs anyway, unheld
                log.warning("no hold message for background work (queue unavailable)", exc_info=True)
            return await work
        finally:
            self.awake.discard(token)

    async def _to_poison(self, msg, reason: str) -> None:
        log.warning("inbox message → poison queue: %s", reason)
        await self.poison.send_message(msg.content)
        await self.queue.delete_message(msg)
        self.stats["poison"] += 1

    async def handle(self, m: SubmitMessage) -> None:
        app, s = self.app, self.app.settings
        if m.type == "erase":
            await app.erase_job(m.job_id)
            self.stats["erased"] += 1
            return
        if m.type == "resume":
            return  # only holds its job (drain_once); the job resumes on its own
        if m.type != "submit" or m.content_type not in (PDF_MIME, DOCX_MIME) or not m.blob_key:
            raise ValueError(f"unsupported message type/content: {m.type} {m.content_type}")
        async with app.pool.acquire() as conn:
            if await conn.fetchval("SELECT 1 FROM jobs WHERE id=$1", m.job_id):
                self.stats["duplicate"] += 1  # redelivery: the job exists (its file may already be in clean/)
                return
            if await conn.fetchval("SELECT 1 FROM erased_jobs WHERE job_id=$1", m.job_id):
                # Withdrawn by the student (replaced or deleted) before it was picked up: dropped, file included.
                await app.blobs.delete(m.blob_key)
                self.stats["erased"] += 1
                return
        if not 0 < m.size_bytes <= s.max_file_bytes:
            raise ValueError("size out of range")
        if not await app.blobs.exists(m.blob_key):
            # Should not happen: nothing deletes a quarantine file on a timer, and the site writes the file before
            # the message. If it is gone anyway (deleted by hand, a storage incident), the job fails visibly and the
            # site is told, rather than the submission vanishing with the student's status stuck on "processing".
            if await self._create_job(m, failed="upload_missing"):
                await app.notify_status(m.job_id, "failed", error_code="upload_missing")
            return
        if not await self._create_job(m):
            return
        await app.notify_status(m.job_id, "processing")
        await app.advance(m.job_id)
        skill_links.on_upload(app)

    async def _create_job(self, m: SubmitMessage, failed: str | None = None) -> bool:
        """The job row (status `queued`, or `failed` with the error code `failed`). False if it already existed."""
        s = self.app.settings
        async with self.app.pool.acquire() as conn:
            result = await conn.execute(
                """INSERT INTO jobs(id, source, client_ref, status, priority, pipeline_version, source_sha256, blob_key,
                   content_type, size_bytes, deadline_at, error_code, completed_at)
                   VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,CASE WHEN $12::text IS NULL THEN NULL ELSE now() END)
                   ON CONFLICT (id) DO NOTHING""",
                m.job_id,
                m.source,
                m.client_ref,
                "failed" if failed else "queued",
                max(0, min(9, m.priority)),
                s.pipeline_version,
                m.sha256,
                m.blob_key,
                m.content_type,
                m.size_bytes,
                dt.datetime.now(dt.UTC) + dt.timedelta(seconds=s.job_deadline_s),
                failed,
            )
        if result.endswith("0"):
            self.stats["duplicate"] += 1
            return False
        self.stats["failed" if failed else "created"] += 1
        return True
