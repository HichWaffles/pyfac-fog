"""The orchestrator's leader runtime (spec 01 §7–§11, §14): engine, scheduler, executors, result acceptance,
retry rules, leases and node liveness.

Single process: components signal each other with in-process events instead of Postgres LISTEN/NOTIFY
(equivalent while there is one orchestrator); periodic sweeps keep correctness if an event is missed."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import fnmatch
import hashlib
import hmac
import json
import logging
import random
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import asyncpg
import httpx

from core.handlers import Context
from core.llm.base import Embedder, LLMClient
from core.registry import run_task, spec_for
from core.schemas.profile import CandidateProfile
from core.schemas.text import ExtractTextOutput
from orchestrator import pipeline, qos
from orchestrator.blobs import blob_store
from orchestrator.crypto import Vault
from orchestrator.settings import Settings
from orchestrator.store import TERMINAL, insert_tasks
from orchestrator.traffic import Traffic

log = logging.getLogger("orchestrator")

DOCUMENT_ERRORS = pipeline.DOCUMENT_ERRORS
INTERNAL = {
    "scan": pipeline.run_scan,
    "link_prepare": pipeline.run_link_prepare,
    "link_retrieve": pipeline.run_link_retrieve,
    "finalize_skills": pipeline.run_finalize_skills,
    "persist": pipeline.run_persist,
    "offer_persist": pipeline.run_offer_persist,
    "relink_prepare": pipeline.run_relink_prepare,
    "relink_apply": pipeline.run_relink_apply,
}


# A batch re-extraction's jobs: behind new uploads (priority 5), ahead of relinks (1); and the extra deadline each place
# in the batch adds (a CV takes a few minutes on the 4 local model slots).
REEXTRACT_BATCH_PRIORITY = 2
REEXTRACT_BATCH_SPACING_S = 300


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def profile_prefill(profile: dict | None) -> dict | None:
    """What the pyfac site needs to prefill the student's profile card, from the finished profile: their own name,
    contact links and academic status, nothing else (the site never receives the CV's content)."""
    if not profile:
        return None
    meta = profile.get("metadata") or {}
    contact = meta.get("contact") or {}
    out = {
        "first_name": contact.get("first_name"),
        "last_name": contact.get("last_name"),
        "email": contact.get("email"),
        "phone": contact.get("phone"),
        "linkedin_url": contact.get("linkedin_url"),
        "github_url": contact.get("github_url"),
        "academic_status": meta.get("academic_status"),
        "institution": meta.get("institution"),
        "establishment": meta.get("establishment"),
    }
    return {k: v for k, v in out.items() if v} or None


@dataclass
class LiveNode:
    view: qos.NodeView
    queue: asyncio.Queue
    status: str = "active"
    last_seen: float = field(default_factory=time.time)
    hb_times: deque = field(default_factory=lambda: deque(maxlen=60))
    ping_sent: dict = field(default_factory=dict)
    public_key: Any = None
    session_id: str = ""
    closed: bool = False  # its Session ended: only a new Session (a new LiveNode) is ever active again
    db_seen: float = 0.0  # when last_seen_at was last written (the admin app reads it from the database)
    name: str = ""  # its display name, from enrollment


class BlobSource:
    def __init__(self, blobs, key: str):
        self.blobs, self.key = blobs, key

    async def read(self) -> bytes:
        return await self.blobs.get(self.key)


class App:
    def __init__(
        self, settings: Settings, pool: asyncpg.Pool, *, llm: LLMClient | None, embedder: Embedder | None, pki=None
    ):
        self.settings = settings
        self.pool = pool
        self.blobs = blob_store(settings)
        self.vault = Vault(settings.data_encryption_key)
        self.llm, self.embedder, self.pki = llm, embedder, pki
        self.nodes: dict[str, LiveNode] = {}
        self.decisions: deque = deque(maxlen=1000)
        self.traffic = Traffic()  # what comes in and goes out (orchestrator/traffic.py)
        self.internal_sem = asyncio.Semaphore(4)
        self.local_sem = asyncio.Semaphore(settings.local_concurrency)
        self.local_busy = 0
        self.wake = asyncio.Event()
        self.total_assignments: dict[str, int] = {}
        self._dirty: set[tuple[str, str]] = set()
        self._presence: dict[str, qos.Presence] = {}
        self._scored_at = 0.0
        self.llm_quantizations = {q.strip().upper() for q in settings.llm_quantizations.split(",") if q.strip()}
        self.embed_digest = settings.embed_digest
        self._loops: list[asyncio.Task] = []
        self._running: set[asyncio.Task] = set()
        # The local and internal attempts this process is running: any other active one is an orphan (_lease_loop).
        self._mine: set[str] = set()
        self.stopping = False

    # ── lifecycle ─────────────────────────────────────────────────────
    async def start(self) -> None:
        await self._load_nodes()
        if self.settings.mode == "fog" and not self.embed_digest:
            self.embed_digest = await self._ollama_embed_digest()
        await self._recover()
        loops = [
            self._scheduler_loop(),
            self._sweep_loop(),
            self._lease_loop(),
            self._liveness_loop(),
            self._flush_loop(),
            self._relink_loop(),
            self._retention_loop(),
            self._health_loop(),
        ]
        if self.settings.mode == "fog" and self.settings.hedge_types:
            loops.append(self._hedge_loop())
        if self.settings.site_callback_url:
            loops.append(self._webhook_loop())
        if self.settings.inbox_backend == "azure_queue":
            from orchestrator.inbox import Inbox

            self.inbox = Inbox(self)
            loops.append(self.inbox.run())
        self._loops = [asyncio.create_task(c) for c in loops]

    async def _health_loop(self) -> None:
        """Records the orchestrator's health for the admin app every HEALTH_SNAPSHOT_S while it runs, and every 5 s
        while something is still starting (ClamAV loads its signatures after each wake), so the admin app shows it
        ready seconds after it is, not up to a minute later."""
        from orchestrator.admin import record_health

        started = dt.datetime.now(dt.UTC)
        while True:
            checks: dict = {}
            try:
                checks = await record_health(self, started)
            except Exception:
                log.exception("health snapshot failed")
            starting = any(c.get("starting") for c in checks.values() if isinstance(c, dict))
            await asyncio.sleep(5 if starting else self.settings.health_snapshot_s)

    async def stop(self) -> None:
        self.stopping = True  # the scheduler hands out nothing more
        for live in self.nodes.values():
            live.queue.put_nowait(("drain", None))  # laptops finish what they run; they deliver it on reconnecting
        # The steps running on the host itself (scan, merge, linking lookups, saving) finish before it goes: an update
        # (docker stop, with a grace period above this) then cuts nothing short. Past stop_wait_s, what's left is redone
        # at the next start (_recover), at no attempt's cost.
        deadline = time.time() + self.settings.stop_wait_s
        while self._mine and time.time() < deadline:
            await asyncio.sleep(0.25)
        if self._mine:
            log.warning(
                "stopping with %d host step(s) still running: they run again at the next start", len(self._mine)
            )
        for t in self._loops:
            t.cancel()
        await self._flush_stats()
        if getattr(self, "inbox", None):
            await self.inbox.close()
        if hasattr(self.blobs, "close"):
            await self.blobs.close()

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def _owned(self, attempt_id: str, coro) -> None:
        """Runs a local or internal attempt, marked as this process's while it runs."""
        try:
            await coro
        finally:
            self._mine.discard(attempt_id)

    async def _ollama_embed_digest(self) -> str:
        """The digest of the embedding model Ollama serves us, which laptops must hold too (qos.embedding_compatible).
        '' when embeddings don't come from Ollama, or it can't say: then only the model name and size are checked."""
        if (self.settings.embed_backend or self.settings.llm_backend) != "ollama":
            return ""
        try:
            async with httpx.AsyncClient(base_url=self.settings.ollama_url.rstrip("/"), timeout=10) as http:
                models = (await http.get("/api/tags")).json().get("models", [])
        except (httpx.HTTPError, ValueError):
            log.warning("couldn't read the embedding model's digest from Ollama: laptops' builds aren't checked")
            return ""
        name = self.settings.embed_model
        digest = next((m.get("digest", "") for m in models if m.get("name") in (name, f"{name}:latest")), "")
        if digest:
            log.info("laptops must hold %s build %s", name, digest[:12])
        return digest

    async def _load_nodes(self) -> None:
        async with self.pool.acquire() as conn:
            self._stats_rows = {
                (str(r["node_id"]), r["task_type"]): r["stats"]
                for r in await conn.fetch("SELECT node_id, task_type, stats FROM node_stats")
            }
            for r in await conn.fetch("SELECT id, presence FROM nodes WHERE presence IS NOT NULL"):
                raw = r["presence"]
                self._presence[str(r["id"])] = qos.Presence(
                    **{k: v for k, v in raw.items() if k in qos.Presence.__dataclass_fields__}
                )

    def presence_for(self, node_id: str) -> qos.Presence:
        """One record per node, shared by its successive sessions."""
        return self._presence.setdefault(node_id, qos.Presence())

    def end_session(self, live: LiveNode) -> None:
        """Folds a finished session's heartbeats into the node's record; tasks still running on it count a drop
        (a stopping laptop hands its tasks back first, so it doesn't)."""
        v, p = live.view, live.view.presence
        p.decay(time.time())
        p.expected += v.expected_heartbeats
        p.received += min(v.received_heartbeats, v.expected_heartbeats)
        v.expected_heartbeats = v.received_heartbeats = 0
        if v.active > 0 and not self.stopping:
            p.drops += 1

    def stats_for(self, node_id: str) -> dict[str, qos.TypeStats]:
        out = {}
        for (nid, ttype), raw in getattr(self, "_stats_rows", {}).items():
            if nid == node_id:
                out[ttype] = qos.TypeStats(**{k: v for k, v in raw.items() if k in qos.TypeStats.__dataclass_fields__})
        return out

    async def _recover(self) -> None:
        """Leader startup (spec 01 §8.5)."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch("""UPDATE task_attempts SET outcome='failed', error_code='orchestrator_restart',
                finished_at=now() WHERE outcome='active' AND executor IN ('internal','local') RETURNING task_id""")
            for r in rows:
                await conn.execute(
                    """UPDATE tasks SET status='ready', ready_at=now(),
                    local_attempts=GREATEST(local_attempts-1,0) WHERE id=$1 AND status IN ('leased','running')""",
                    r["task_id"],
                )
            await conn.execute("""UPDATE task_attempts SET lease_expires_at = now() + interval '60 seconds',
                ack_deadline = COALESCE(ack_deadline, now()) + interval '60 seconds'
                WHERE outcome='active' AND executor='node'""")
            jobs = [r["id"] for r in await conn.fetch("SELECT id FROM jobs WHERE status IN ('queued','running')")]
        for j in jobs:
            await self.advance(j)

    # ── engine ────────────────────────────────────────────────────────
    async def advance(self, job_id) -> None:
        try:
            await self._advance(job_id)
        except Exception as exc:
            # One job whose stored state can't be planned (a bug, or data from an older pipeline version) must not
            # take the orchestrator down: it fails on its own, with the reason. A leftover job from before a schema
            # change had stopped startup (_recover → advance) on 2026-10-13.
            log.exception("planning job %s failed", job_id)
            cancels: list[tuple[str, str]] = []
            async with self.pool.acquire() as conn, conn.transaction():
                job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1 FOR UPDATE", job_id)
                if job is not None and job["status"] in ("queued", "running"):
                    # A bug: retrying can't help until the code changes, so it is parked for a person at once.
                    cancels = await self._stall(
                        conn, job, "internal_error", f"planning failed: {type(exc).__name__}: {exc}"[:500]
                    )
            for node_id, attempt_id in cancels:
                self.send(node_id, "cancel", (attempt_id, "job_cancelled"))

    async def _advance(self, job_id) -> None:
        cancels: list[tuple[str, str]] = []
        async with self.pool.acquire() as conn, conn.transaction():
            job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1 FOR UPDATE", job_id)
            if job is None or job["status"] not in ("queued", "running"):
                return
            for _ in range(12):
                tasks = await conn.fetch("SELECT * FROM tasks WHERE job_id=$1 ORDER BY created_at, id", job_id)
                changed = await self._release_pending(conn, tasks)
                if changed:
                    continue
                decision = await pipeline.plan(self, conn, job, tasks)
                if isinstance(decision, pipeline.Fail):
                    cancels = await self._job_failure(conn, job, decision.code, decision.detail)
                    break
                if decision and await insert_tasks(conn, job_id, job["priority"], decision):
                    continue
                break
            phase = await conn.fetchval(
                """SELECT phase FROM tasks WHERE job_id=$1 AND status NOT IN
                ('succeeded','dead','cancelled') ORDER BY created_at DESC LIMIT 1""",
                job_id,
            )
            if phase:
                await conn.execute("UPDATE jobs SET phase=$2, updated_at=now() WHERE id=$1", job_id, phase)
        for node_id, attempt_id in cancels:
            self.send(node_id, "cancel", (attempt_id, "job_cancelled"))
        self.wake.set()

    async def _release_pending(self, conn, tasks) -> bool:
        by_id = {t["id"]: t for t in tasks}
        changed = False
        for t in tasks:
            if t["status"] != "pending":
                continue
            deps = [by_id[d]["status"] for d in t["depends_on"] if d in by_id]
            if (
                t["dependency_mode"] == "finished"
                and all(s in TERMINAL for s in deps)
                or all(s == "succeeded" for s in deps)
            ):
                inp = await pipeline.build_released_input(conn, t)
                if inp is not None:
                    await conn.execute("UPDATE task_payloads SET input=$2 WHERE task_id=$1", t["id"], inp)
                await conn.execute(
                    "UPDATE tasks SET status='ready', ready_at=now() WHERE id=$1 AND status='pending'", t["id"]
                )
                changed = True
            elif t["dependency_mode"] == "succeeded" and any(s in ("dead", "cancelled") for s in deps):
                await conn.execute(
                    """UPDATE tasks SET status='cancelled', finished_at=now(), last_error='dependency_failed'
                    WHERE id=$1 AND status='pending'""",
                    t["id"],
                )
                changed = True
        return changed

    async def _job_failure(self, conn, job, code: str, detail: str) -> list[tuple[str, str]]:
        """A problem with the document ends the job and the student is told why; any other failure is ours."""
        if code in pipeline.STUDENT_FAILURES or code == "cancelled":
            return await self._fail_job(conn, job, code, detail)
        return await self._system_failure(conn, job, code, detail)

    async def _system_failure(self, conn, job, code: str, detail: str) -> list[tuple[str, str]]:
        """A failure on our side (a deadline, a model, scanner or storage error, a dead internal step). The student
        must not hear of it: the CV is kept, the steps that died run again after a growing wait, and the site keeps
        showing "taking longer than usual". After JOB_SYSTEM_RETRIES attempts the job is parked as `stalled`."""
        retries = job["system_retries"] + 1
        if retries > self.settings.job_system_retries:
            return await self._stall(conn, job, code, detail)
        wait_s = min(self.settings.system_retry_max_s, self.settings.system_retry_base_s * 2 ** (retries - 1))
        log.warning(
            "job %s: %s on our side (%s); retry %d of %d in %d s",
            job["id"],
            code,
            detail[:200],
            retries,
            self.settings.job_system_retries,
            wait_s,
        )
        await conn.execute(
            """UPDATE jobs SET system_retries=$2, error_code=$3, error_detail=$4, updated_at=now(),
            deadline_at = now() + make_interval(secs => $5) WHERE id=$1""",
            job["id"],
            retries,
            code,
            detail[:500],
            float(wait_s + pipeline.job_deadline_s(self.settings, job["profile"])),
        )
        await self._reset_failed_tasks(conn, job["id"], wait_s)
        return []

    async def _stall(self, conn, job, code: str, detail: str) -> list[tuple[str, str]]:
        """Parked for a person: logged as an error, no webhook (the student still sees their CV being reviewed),
        nothing deleted. POST /admin/jobs/{id}/retry resumes it."""
        log.error("job %s stalled: %s: %s", job["id"], code, detail[:300])
        await conn.execute(
            """UPDATE jobs SET status='stalled', error_code=$2, error_detail=$3, updated_at=now()
            WHERE id=$1""",
            job["id"],
            code,
            detail[:500],
        )
        rows = await conn.fetch(
            """UPDATE task_attempts a SET outcome='cancelled', finished_at=now() FROM tasks t
            WHERE a.task_id=t.id AND t.job_id=$1 AND a.outcome='active' RETURNING a.id, a.node_id""",
            job["id"],
        )
        await conn.execute(
            """UPDATE tasks SET status='ready', ready_at=now() WHERE job_id=$1
            AND status IN ('leased','running')""",
            job["id"],
        )
        return [(str(r["node_id"]), str(r["id"])) for r in rows if r["node_id"]]

    async def _reset_failed_tasks(self, conn, job_id, wait_s: float) -> None:
        """The job's dead steps become ready again (with fresh attempt counts, held for `wait_s`), and the steps that
        were cancelled because they depended on them wait again."""
        await conn.execute(
            """UPDATE tasks SET status='ready', hold_until = now() + make_interval(secs => $2),
            ready_at=now(), fog_attempts=0, local_attempts=0, excluded_nodes='{}', force_local=false, last_error=NULL,
            finished_at=NULL WHERE job_id=$1 AND status='dead'""",
            job_id,
            float(wait_s),
        )
        await conn.execute(
            """UPDATE tasks SET status='pending', last_error=NULL, finished_at=NULL
            WHERE job_id=$1 AND status='cancelled' AND last_error='dependency_failed'""",
            job_id,
        )

    async def retry_job(self, job_id) -> bool:
        """Admin: resume a stalled job (after the cause is fixed) with a fresh retry count and deadline."""
        async with self.pool.acquire() as conn, conn.transaction():
            job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1 FOR UPDATE", job_id)
            if job is None or job["status"] != "stalled":
                return False
            await conn.execute(
                """UPDATE jobs SET status='running', system_retries=0, error_code=NULL, error_detail=NULL,
                deadline_at = now() + make_interval(secs => $2), updated_at=now() WHERE id=$1""",
                job_id,
                float(pipeline.job_deadline_s(self.settings, job["profile"])),
            )
            await self._reset_failed_tasks(conn, job_id, 0)
        # Scale to zero: a queue message holds the resumed job until it settles, so the app is not scaled down mid-job.
        if self.settings.inbox_hold_until_settled and getattr(self, "inbox", None):
            await self.inbox.enqueue_resume(job_id)
        await self.advance(job_id)
        return True

    async def reextract_job(
        self, job_id, requested_by: str, *, priority: int | None = None, extra_deadline_s: float = 0
    ) -> str | None:
        """Admin (the owner only; the admin app checks who asks): the CV read again from its stored file, from text
        extraction on, with the "not a resume" gate skipped (jobs.skip_gate). The scan is kept: same file, already
        clean. The site hears "processing", then the new result. Returns why it can't, or None once it started.
        `priority` / `extra_deadline_s`: for a batch (reextract_jobs), behind new uploads and given time to wait."""
        async with self.pool.acquire() as conn, conn.transaction():
            job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1 FOR UPDATE", job_id)
            if job is None or job["relink_of"] is not None:
                return "not_found"
            if job["status"] in ("queued", "running"):
                return "busy"
            scanned = await conn.fetchval("SELECT status FROM tasks WHERE job_id=$1 AND type='scan'", job_id)
            if scanned != "succeeded" or not job["blob_key"].startswith("clean/"):
                return "no_clean_file"
            if not await self.blobs.exists(job["blob_key"]):
                return "file_gone"
            await conn.execute("DELETE FROM tasks WHERE job_id=$1 AND type <> 'scan'", job_id)
            await conn.execute("DELETE FROM job_documents WHERE job_id=$1", job_id)
            # Read again by the code running now: the job (and so the profile) carries its version, not the first one's.
            await conn.execute(
                """UPDATE jobs SET status='running', phase='ingest', skip_gate=true, system_retries=0,
                error_code=NULL, error_detail=NULL, warnings='{}', completed_at=NULL, raw_purged_at=NULL,
                priority = COALESCE($3, priority), deadline_at = now() + make_interval(secs => $2), updated_at=now(),
                pipeline_version = $4
                WHERE id=$1""",
                job_id,
                float(pipeline.job_deadline_s(self.settings, job["profile"]) + extra_deadline_s),
                priority,
                self.settings.pipeline_version,
            )
            await self.notify_status(job_id, "processing", conn=conn)
        log.warning("job %s: re-extraction asked by %s", job_id, requested_by)
        if self.settings.inbox_hold_until_settled and getattr(self, "inbox", None):
            await self.inbox.enqueue_resume(job_id)
        await self.advance(job_id)
        return None

    async def reextract_jobs(self, job_ids: list, requested_by: str) -> dict[str, int]:
        """The owner's "re-extract all": each job as reextract_job, at priority 2 (a student's new upload, at 5, goes
        first) and with 5 more minutes of deadline per place in the batch, since they share the same model slots and
        rate limits (the LLM client waits out 429s). Returns how many started and why the others didn't."""
        counts: dict[str, int] = {}
        for place, job_id in enumerate(dict.fromkeys(job_ids)):
            reason = await self.reextract_job(
                job_id,
                requested_by,
                priority=REEXTRACT_BATCH_PRIORITY,
                extra_deadline_s=place * REEXTRACT_BATCH_SPACING_S,
            )
            counts[reason or "started"] = counts.get(reason or "started", 0) + 1
        log.warning("re-extraction of %d CVs asked by %s: %s", len(job_ids), requested_by, counts)
        return counts

    def workers_available(self) -> bool:
        """Something can run the job's tasks: the orchestrator itself in single mode, a connected node in fog mode.
        While nothing can, job deadlines stop counting: a CV waiting for a laptop is not late."""
        return self.settings.mode == "single" or any(n.status == "active" and not n.closed for n in self.nodes.values())

    async def _fail_job(self, conn, job, code: str, detail: str) -> list[tuple[str, str]]:
        log.warning("job %s failed: %s", job["id"], code)
        await conn.execute(
            """UPDATE jobs SET status='failed', error_code=$2, error_detail=$3, completed_at=now(),
            updated_at=now() WHERE id=$1""",
            job["id"],
            code,
            detail[:500],
        )
        await conn.execute(
            """UPDATE tasks SET status='cancelled', finished_at=now() WHERE job_id=$1
            AND status NOT IN ('succeeded','dead','cancelled')""",
            job["id"],
        )
        rows = await conn.fetch(
            """UPDATE task_attempts a SET outcome='cancelled', finished_at=now() FROM tasks t
            WHERE a.task_id=t.id AND t.job_id=$1 AND a.outcome='active' RETURNING a.id, a.node_id""",
            job["id"],
        )
        await self.notify_status(job["id"], "failed", conn=conn, error_code=code)
        return [(str(r["node_id"]), str(r["id"])) for r in rows if r["node_id"]]

    # ── site integration (spec 01 §16.0, §17.2) ───────────────────────
    async def notify_status(
        self, job_id, status: str, *, conn=None, error_code: str | None = None, prefill: dict | None = None
    ) -> None:
        """Queues a signed status webhook for site-submitted jobs (outbox: delivered and retried by _webhook_loop)."""
        if not self.settings.site_callback_url:
            return

        async def write(c):
            job = await c.fetchrow("SELECT source, client_ref FROM jobs WHERE id=$1", job_id)
            if job is None or job["source"] != "pyfac-site":
                return
            body = {
                "job_id": str(job_id),
                "client_ref": job["client_ref"],
                "status": status,
                "error_code": error_code,
                "at": utcnow().isoformat(),
            }
            if prefill:
                body["prefill"] = prefill
            await c.execute(
                "INSERT INTO webhook_outbox(job_id, url, body) VALUES($1,$2,$3)",
                job_id,
                self.settings.site_callback_url,
                body,
            )

        if conn is not None:
            await write(conn)
        else:
            async with self.pool.acquire() as c:
                await write(c)

    def sign_webhook(self, raw: bytes, now: int | None = None) -> str:
        t = now or int(time.time())
        mac = hmac.new(self.settings.site_callback_secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
        return f"t={t},v1={mac}"

    async def _webhook_loop(self) -> None:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            while True:
                try:
                    async with self.pool.acquire() as conn:
                        due = await conn.fetch("""SELECT * FROM webhook_outbox WHERE delivered_at IS NULL AND attempts < 8
                            AND next_at <= now() ORDER BY id LIMIT 50""")
                    for row in due:
                        raw = json.dumps(row["body"], separators=(",", ":")).encode()
                        try:
                            r = await client.post(
                                row["url"],
                                content=raw,
                                headers={"Content-Type": "application/json", "X-Signature": self.sign_webhook(raw)},
                            )
                            ok, err = 200 <= r.status_code < 300, f"HTTP {r.status_code}"
                        except httpx.HTTPError as exc:
                            ok, err = False, type(exc).__name__
                        async with self.pool.acquire() as conn:
                            if ok:
                                await conn.execute(
                                    "UPDATE webhook_outbox SET delivered_at=now(), attempts=attempts+1 WHERE id=$1",
                                    row["id"],
                                )
                            else:
                                await conn.execute(
                                    """UPDATE webhook_outbox SET attempts=attempts+1, last_error=$2,
                                    next_at = now() + make_interval(secs => LEAST(1800, 10 * power(3, attempts)))
                                    WHERE id=$1""",
                                    row["id"],
                                    err,
                                )
                except Exception:
                    log.exception("webhook loop failed")
                await asyncio.sleep(1)

    async def erase_job(self, job_id) -> None:
        """`erase` from the site (replacement or deletion): cancel if active, then delete the file and every row."""
        cancels = []
        async with self.pool.acquire() as conn, conn.transaction():
            # Remembered even when the job doesn't exist yet: its submit may still be waiting in the queue.
            await conn.execute("INSERT INTO erased_jobs(job_id) VALUES($1) ON CONFLICT DO NOTHING", job_id)
            job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1 FOR UPDATE", job_id)
            if job is None:
                return
            if job["status"] in ("queued", "running"):
                cancels = await self._fail_job(conn, job, "cancelled", "erased by the submitter")
            await conn.execute("DELETE FROM jobs WHERE id=$1", job_id)
        for nid, aid in cancels:
            self.send(nid, "cancel", (aid, "job_cancelled"))
        await self.blobs.delete(job["blob_key"])

    async def _retention_loop(self) -> None:
        while True:
            try:
                await self.purge_raw()
            except Exception:
                log.exception("retention purge failed")
            await asyncio.sleep(self.settings.retention_poll_s)

    async def purge_raw(self, now: dt.datetime | None = None) -> dict:
        """Raw CV data of jobs finished more than RAW_RETENTION_DAYS ago: the encrypted text and every task payload,
        the relink jobs' included, and the clean file unless KEEP_SOURCE_FILES (spec 01 §18). Profiles, mentions and
        embeddings stay until the job is erased; link_state keeps relinking possible."""
        now = now or utcnow()
        cutoff = now - dt.timedelta(days=self.settings.raw_retention_days)
        stats = {"jobs": 0, "payloads": 0, "tokens": 0, "webhooks": 0}
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id, blob_key, profile FROM jobs
                WHERE status IN ('completed','failed','cancelled') AND raw_purged_at IS NULL
                  AND coalesce(completed_at, updated_at) < $1
                ORDER BY coalesce(completed_at, updated_at) LIMIT 500""",
                cutoff,
            )
        for row in rows:
            # A relink job shares its original's file; with KEEP_SOURCE_FILES the file stays until the student erases it.
            if row["profile"] != "relink" and not self.settings.keep_source_files:
                await self.blobs.delete(row["blob_key"])
            async with self.pool.acquire() as conn, conn.transaction():
                await conn.execute("DELETE FROM job_documents WHERE job_id=$1", row["id"])
                deleted = await conn.execute(
                    """DELETE FROM task_payloads p USING tasks t
                    WHERE p.task_id = t.id AND t.job_id = $1""",
                    row["id"],
                )
                await conn.execute("UPDATE jobs SET raw_purged_at=$2 WHERE id=$1", row["id"], now)
            stats["jobs"] += 1
            stats["payloads"] += int(deleted.split()[-1])
        async with self.pool.acquire() as conn:
            stats["tokens"] = int(
                (
                    await conn.execute("DELETE FROM enrollment_tokens WHERE expires_at < $1 AND used_at IS NULL", now)
                ).split()[-1]
            )
            stats["webhooks"] = int(
                (
                    await conn.execute(
                        "DELETE FROM webhook_outbox WHERE delivered_at < $1", now - dt.timedelta(days=30)
                    )
                ).split()[-1]
            )
        if any(stats.values()):
            log.info("retention purge: %s", stats)
        return stats

    async def _relink_loop(self) -> None:
        """Profiles linked against an older ontology revision get a relink job (spec 01 §6.6): oldest first, at
        priority 1, at most RELINK_MAX_ACTIVE at a time, and only once the new revision is fully indexed."""
        while True:
            await asyncio.sleep(self.settings.relink_poll_s)
            try:
                await self.schedule_relinks()
            except Exception:
                log.exception("relink scheduling failed")

    async def schedule_relinks(self) -> int:
        if self.settings.relink_max_active <= 0:
            return 0
        from orchestrator import ontology

        status = await ontology.index_status(self.pool, self.settings.embed_model)
        if not status["ready"]:
            return 0
        async with self.pool.acquire() as conn:
            active = await conn.fetchval(
                "SELECT count(*) FROM jobs WHERE profile='relink' AND status IN ('queued','running')"
            )
            due = await conn.fetch(
                """SELECT p.job_id, j.pipeline_version, j.source_sha256, j.blob_key, j.content_type, j.size_bytes
                FROM profiles p JOIN jobs j ON j.id = p.job_id
                WHERE p.ontology_revision IS DISTINCT FROM $1 AND j.profile <> 'relink'
                  AND NOT EXISTS (SELECT 1 FROM jobs r WHERE r.relink_of = p.job_id AND r.status IN ('queued','running','stalled'))
                  AND NOT EXISTS (SELECT 1 FROM jobs r WHERE r.relink_of = p.job_id AND r.status = 'failed'
                                  AND r.created_at > now() - interval '1 day')
                ORDER BY p.created_at LIMIT $2""",
                status["revision"],
                max(0, self.settings.relink_max_active - active),
            )
            created = []
            for row in due:
                job_id = uuid.uuid4()
                await conn.execute(
                    """INSERT INTO jobs(id, source, status, profile, priority, pipeline_version, source_sha256,
                    blob_key, content_type, size_bytes, deadline_at, relink_of)
                    VALUES($1,'relink','queued','relink',1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT DO NOTHING""",
                    job_id,
                    row["pipeline_version"],
                    row["source_sha256"],
                    row["blob_key"],
                    row["content_type"],
                    row["size_bytes"],
                    utcnow() + dt.timedelta(hours=24),
                    row["job_id"],
                )
                created.append(job_id)
        for job_id in created:
            await self.advance(job_id)
        if created:
            log.info("relink: %d profile(s) queued for ontology revision %s", len(created), status["revision"])
        return len(created)

    async def _sweep_loop(self) -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(2)
            elapsed, last = time.monotonic() - last, time.monotonic()
            try:
                available = self.workers_available()
                if not available:
                    # Nothing can run tasks (fog mode, no laptop connected): deadlines neither count nor fire.
                    async with self.pool.acquire() as conn:
                        await conn.execute(
                            """UPDATE jobs SET deadline_at = deadline_at + make_interval(secs => $1)
                            WHERE status IN ('queued','running')""",
                            float(elapsed),
                        )
                async with self.pool.acquire() as conn:
                    jobs = await conn.fetch("SELECT id, deadline_at FROM jobs WHERE status IN ('queued','running')")
                for j in jobs:
                    if available and j["deadline_at"] < utcnow():
                        async with self.pool.acquire() as conn, conn.transaction():
                            job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1 FOR UPDATE", j["id"])
                            if job["status"] in ("queued", "running"):
                                for nid, aid in await self._job_failure(
                                    conn, job, "deadline_exceeded", "job deadline passed"
                                ):
                                    self.send(nid, "cancel", (aid, "job_cancelled"))
                    else:
                        await self.advance(j["id"])
            except Exception:
                log.exception("sweep failed")

    # ── scheduler ─────────────────────────────────────────────────────
    async def _scheduler_loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=self.settings.sched_tick_ms / 1000)
            except TimeoutError:
                pass
            self.wake.clear()
            if self.stopping:
                return
            try:
                await self.tick()
            except Exception:
                log.exception("scheduler tick failed")

    def _local_allowed(self, task_type: str) -> bool:
        if self.settings.mode == "single":
            return True
        if not self.settings.local_allowed_in_fog or self.llm is None:
            return False
        return any(fnmatch.fnmatch(task_type, p.strip()) for p in self.settings.local_fallback_types.split(","))

    async def tick(self) -> None:
        async with self.pool.acquire() as conn:
            ready = await conn.fetch("""SELECT t.*, j.content_type, j.priority AS job_priority FROM tasks t
                JOIN jobs j ON j.id = t.job_id WHERE t.status='ready' AND (t.hold_until IS NULL OR t.hold_until <= now())
                AND j.status IN ('queued','running') ORDER BY t.priority DESC, t.ready_at LIMIT 200""")
        now = time.time()
        live = [n.view for n in self.nodes.values() if n.status == "active"]
        for t in ready:
            if t["kind"] == "internal":
                if self.internal_sem.locked():
                    continue
                await self._assign(t, "internal")
                continue
            if self.settings.mode == "single" or t["force_local"]:
                if self.local_busy < self.settings.local_concurrency:
                    await self._assign(t, "local")
                continue
            task = qos.TaskView(
                id=t["id"],
                type=t["type"],
                work_units=t["est_work_units"],
                pii=bool(t["requirements"].get("pii")),
                content_type=t["requirements"].get("content_type"),
                excluded=frozenset(str(x) for x in t["excluded_nodes"]),
                previous_node=await self._previous_node(t),
            )
            best, ranked = qos.choose(
                live,
                task,
                now,
                total_assignments=self.total_assignments.get(t["type"], 0),
                explore_c=self.settings.explore_c,
                affinity_bonus=self.settings.affinity_bonus,
            )
            waited = now - t["ready_at"].timestamp() > self.settings.no_node_fallback_s
            if best is None and waited and self._local_allowed(t["type"]):
                if self.local_busy < self.settings.local_concurrency:
                    await self._assign(t, "local")
                continue
            if (
                best is None
                and waited
                and task.excluded
                and (t["last_error"] or "").split(":")[0] not in pipeline.DOCUMENT_ERRORS
            ):
                # Exclusion is a preference: when only excluded nodes can run the task, one of them gets it again
                # rather than the job waiting for its deadline (MAX_ATTEMPTS still bounds the retries).
                best, ranked = qos.choose(
                    live,
                    dataclasses.replace(task, excluded=frozenset()),
                    now,
                    total_assignments=self.total_assignments.get(t["type"], 0),
                    explore_c=self.settings.explore_c,
                    affinity_bonus=self.settings.affinity_bonus,
                )
            if best is not None:
                self.decisions.append(
                    {"at": now, "task": t["id"], "type": t["type"], "chosen": best.id, "ranked": ranked[:3]}
                )
                # The node's slots share one model server, so attempts already there delay this one.
                queue = best.active
                best.active += 1
                await self._assign(t, "node", best.id, expected_ms=ranked[0]["expected_ms"] * (1 + queue))

    async def _hedge_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                await self.hedge_tick()
            except Exception:
                log.exception("hedging failed")

    async def hedge_tick(self, now: float | None = None) -> int:
        """Backup attempts for slow job-blocking tasks (HEDGE_TYPES, spec 01 §10.5): when a primary attempt runs
        past its node's p95 (or 2 × d̂), the best other node gets the same task; the first accepted result wins
        and the other attempt is superseded. One hedge per task, none while the fleet is saturated."""
        types = [x.strip() for x in self.settings.hedge_types.split(",") if x.strip()]
        live = {n.view.id: n.view for n in self.nodes.values() if n.status == "active"}
        if not types or len(live) < 2:
            return 0
        total = sum(v.max_concurrency for v in live.values())
        free = sum(max(0, v.max_concurrency - v.active) for v in live.values())
        if free < max(1.0, 0.2 * total):
            return 0
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT t.*, a.node_id AS primary_node, a.assigned_at FROM task_attempts a
                JOIN tasks t ON t.id = a.task_id
                WHERE a.outcome='active' AND a.executor='node' AND a.purpose='primary' AND t.type = ANY($1::text[])
                  AND NOT EXISTS (SELECT 1 FROM task_attempts h WHERE h.task_id = t.id AND h.purpose = 'hedge')""",
                types,
            )
        now = now or time.time()
        created = 0
        for t in rows:
            primary = str(t["primary_node"])
            task = qos.TaskView(
                id=t["id"],
                type=t["type"],
                work_units=t["est_work_units"],
                pii=bool(t["requirements"].get("pii")),
                content_type=t["requirements"].get("content_type"),
                excluded=frozenset({str(x) for x in t["excluded_nodes"]} | {primary}),
            )
            if (now - t["assigned_at"].timestamp()) * 1000 < qos.hedge_after_ms(
                live.get(primary), task, self.settings.hedge_min_s * 1000
            ):
                continue
            best, ranked = qos.choose(
                list(live.values()),
                task,
                now,
                total_assignments=self.total_assignments.get(t["type"], 0),
                explore_c=self.settings.explore_c,
                affinity_bonus=0.0,
            )
            if best is None:
                continue
            self.decisions.append(
                {
                    "at": now,
                    "task": t["id"],
                    "type": t["type"],
                    "chosen": best.id,
                    "hedge_of": primary,
                    "ranked": ranked[:3],
                }
            )
            best.active += 1
            await self._assign(t, "node", best.id, expected_ms=ranked[0]["expected_ms"], purpose="hedge")
            log.info("hedge: %s (%s) also sent to %s", t["id"][:8], t["type"], best.id[:8])
            created += 1
        return created

    async def _previous_node(self, t) -> str | None:
        if not t["depends_on"]:
            return None
        async with self.pool.acquire() as conn:
            node = await conn.fetchval(
                """SELECT node_id FROM task_attempts WHERE task_id = ANY($1::text[])
                AND outcome='succeeded' ORDER BY finished_at DESC LIMIT 1""",
                list(t["depends_on"]),
            )
        return str(node) if node else None

    async def _assign(
        self, t, executor: str, node_id: str | None = None, expected_ms: float = 60000, purpose: str = "primary"
    ) -> None:
        attempt_id = uuid.uuid4()
        exec_s = max(self.settings.exec_min_s, self.settings.exec_factor * expected_ms / 1000)
        if executor != "node":
            self._mine.add(str(attempt_id))  # before its row exists, so _lease_loop never sees it unowned
        async with self.pool.acquire() as conn, conn.transaction():
            if purpose == "hedge":
                # A second attempt next to a running one: the task stays as it is and no retry is used up.
                row = await conn.fetchrow(
                    "SELECT * FROM tasks WHERE id=$1 AND status IN ('leased','running') FOR UPDATE", t["id"]
                )
            else:
                row = await conn.fetchrow(
                    """UPDATE tasks SET status = CASE WHEN $2 = 'node' THEN 'leased' ELSE 'running' END,
                    fog_attempts = fog_attempts + ($2 = 'node')::int, local_attempts = local_attempts + ($2 = 'local')::int,
                    first_started_at = COALESCE(first_started_at, now()) WHERE id=$1 AND status='ready' RETURNING *""",
                    t["id"],
                    executor,
                )
            if row is None:
                self._mine.discard(str(attempt_id))
                return
            await conn.execute(
                """INSERT INTO task_attempts(id, task_id, executor, node_id, ack_deadline, lease_expires_at,
                exec_deadline, purpose) VALUES($1,$2,$3,$4,$5,$6,$7,$8)""",
                attempt_id,
                t["id"],
                executor,
                uuid.UUID(node_id) if node_id else None,
                utcnow() + dt.timedelta(seconds=self.settings.ack_timeout_s) if executor == "node" else None,
                utcnow() + dt.timedelta(seconds=3 * self.settings.heartbeat_interval_s) if executor == "node" else None,
                utcnow() + dt.timedelta(seconds=exec_s),
                purpose,
            )
            await conn.execute(
                "UPDATE jobs SET status='running', started_at=COALESCE(started_at, now()) WHERE id=$1 AND status='queued'",
                t["job_id"],
            )
            inp = await conn.fetchval("SELECT input FROM task_payloads WHERE task_id=$1", t["id"])
        self.total_assignments[t["type"]] = self.total_assignments.get(t["type"], 0) + 1
        if executor == "internal":
            self._spawn(self._owned(str(attempt_id), self._run_internal(str(attempt_id), row)))
        elif executor == "local":
            self.local_busy += 1
            self._spawn(self._owned(str(attempt_id), self._run_local(str(attempt_id), row, inp)))
        else:
            deadline = (utcnow() + dt.timedelta(seconds=exec_s)).isoformat()
            if not self.send(node_id, "assign", (str(attempt_id), row, inp, deadline)):
                await self.fail(
                    str(attempt_id), "dispatch_failed", "node connection gone", outcome="failed", count_qos=False
                )

    # ── executors ─────────────────────────────────────────────────────
    async def _run_internal(self, attempt_id: str, task) -> None:
        async with self.internal_sem:
            started = time.perf_counter()
            try:
                async with self.pool.acquire() as conn, conn.transaction():
                    job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1", task["job_id"])
                    output = await INTERNAL[task["type"]](self, conn, job)
                    if task["type"] == "offer_persist":  # offers: no site to tell
                        await conn.execute(
                            """UPDATE jobs SET status='completed', phase='done', completed_at=now(),
                            updated_at=now() WHERE id=$1""",
                            task["job_id"],
                        )
                    if task["type"] in ("persist", "relink_apply"):
                        await conn.execute(
                            """UPDATE jobs SET status='completed', phase='done', completed_at=now(),
                            updated_at=now() WHERE id=$1""",
                            task["job_id"],
                        )
                        # A relink updates the original job's profile: the site re-reads it like a new result.
                        target = job["relink_of"] or task["job_id"]
                        stored = await conn.fetchval("SELECT profile FROM profiles WHERE job_id=$1", target)
                        await self.notify_status(target, "ready", conn=conn, prefill=profile_prefill(stored))
                await self.accept(attempt_id, output, duration_ms=int((time.perf_counter() - started) * 1000))
            except pipeline.TaskFailure as exc:
                await self.fail(attempt_id, exc.code, exc.detail, final=not exc.retry)
            except Exception as exc:
                log.exception("internal task %s failed", task["type"])
                await self.fail(attempt_id, "internal_error", f"{type(exc).__name__}: {exc}")

    async def _run_local(self, attempt_id: str, task, inp: dict) -> None:
        try:
            async with self.local_sem:
                async with self.pool.acquire() as conn:
                    blob_key = await conn.fetchval("SELECT blob_key FROM jobs WHERE id=$1", task["job_id"])
                ctx = Context(llm=self.llm, embedder=self.embedder, source=BlobSource(self.blobs, blob_key))
                result = await run_task(task["type"], inp, ctx)
            if result.error_code:
                await self.fail(attempt_id, result.error_code, result.error_detail or "", usage=result)
            else:
                await self.accept(attempt_id, result.output, usage=result, duration_ms=result.duration_ms)
        finally:
            self.local_busy -= 1
            self.wake.set()

    # ── results (spec 01 §14) ─────────────────────────────────────────
    def _validate(self, task_type: str, output: dict, job) -> tuple[dict, list[str]]:
        if task_type in INTERNAL:
            return output, []
        model = spec_for(task_type).output_model.model_validate(output)
        errors: list[str] = []
        if task_type == "ingest":
            text: ExtractTextOutput = model.text
            lines = text.numbered_text.split("\n")
            if text.source_sha256 != job["source_sha256"]:
                errors.append("source_sha256 mismatch")
            width = len(lines[0].split(":", 1)[0]) - 1  # 'L001' → 3 digits
            if len(lines) != text.line_count or any(
                not line.startswith(f"L{i:0{width}d}: ") for i, line in enumerate(lines, 1)
            ):
                errors.append("line numbering is not contiguous")
            max_pages, max_lines = pipeline.ingest_limits(self.settings, job["profile"])
            if text.line_count > max_lines or (text.page_count or 0) > max_pages:
                errors.append("limits exceeded")
        elif task_type == "merge":
            profile = CandidateProfile.model_validate(model.profile)
            if profile.job_id != str(job["id"]) or profile.source_sha256 != job["source_sha256"]:
                errors.append("profile belongs to another job")
        return model.model_dump(mode="json"), errors

    async def accept(
        self, attempt_id: str, output: dict, *, usage=None, duration_ms: int | None = None, node_id: str | None = None
    ) -> None:
        cancels: list[tuple[str, str]] = []
        async with self.pool.acquire() as conn, conn.transaction():
            att = await conn.fetchrow("SELECT * FROM task_attempts WHERE id=$1 FOR UPDATE", uuid.UUID(attempt_id))
            if att is None or att["outcome"] != "active":
                return
            task = await conn.fetchrow("SELECT * FROM tasks WHERE id=$1 FOR UPDATE", att["task_id"])
            job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1", task["job_id"])
            try:
                clean, errors = self._validate(task["type"], output, job)
            except Exception as exc:
                clean, errors = None, [f"schema: {str(exc)[:200]}"]
            if not errors and task["status"] in TERMINAL:
                await conn.execute(
                    "UPDATE task_attempts SET outcome='superseded', finished_at=now() WHERE id=$1", att["id"]
                )
                return
            if not errors:
                if task["type"] == "ingest":
                    text = clean["text"]
                    await conn.execute(
                        """INSERT INTO job_documents(job_id, text_enc, line_count, page_count, ocr_used,
                        status, source_attempt) VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (job_id) DO NOTHING""",
                        job["id"],
                        self.vault.encrypt(text["numbered_text"]),
                        text["line_count"],
                        text["page_count"],
                        text["ocr_used"],
                        text["status"],
                        att["id"],
                    )
                    if text["warnings"]:
                        await conn.execute(
                            "UPDATE jobs SET warnings = warnings || $2::text[] WHERE id=$1",
                            job["id"],
                            text["warnings"][:20],
                        )
                    clean["text"] = {k: v for k, v in text.items() if k != "numbered_text"} | {"numbered_text": ""}
                await conn.execute(
                    """UPDATE task_attempts SET outcome='succeeded', finished_at=now(), duration_ms=$2,
                    input_tokens=$3, output_tokens=$4, llm_calls=$5, model=$6 WHERE id=$1""",
                    att["id"],
                    duration_ms if duration_ms is not None else (usage.duration_ms if usage else None),
                    getattr(usage, "input_tokens", None),
                    getattr(usage, "output_tokens", None),
                    getattr(usage, "llm_calls", None),
                    getattr(usage, "model", None),
                )
                await conn.execute(
                    "UPDATE task_payloads SET output=$2, output_attempt_id=$3 WHERE task_id=$1",
                    task["id"],
                    clean,
                    att["id"],
                )
                await conn.execute("UPDATE tasks SET status='succeeded', finished_at=now() WHERE id=$1", task["id"])
                rows = await conn.fetch(
                    """UPDATE task_attempts SET outcome='superseded', finished_at=now()
                    WHERE task_id=$1 AND outcome='active' AND id<>$2 RETURNING id, node_id""",
                    task["id"],
                    att["id"],
                )
                cancels = [(str(r["node_id"]), str(r["id"])) for r in rows if r["node_id"]]
        if errors:
            await self.fail(attempt_id, "invalid", "; ".join(errors), outcome="invalid", usage=usage)
            return
        self._record(att, task, "succeeded", duration_ms, clean)
        for nid, aid in cancels:  # the losing hedge/primary: its slot is free again
            if live := self.nodes.get(nid):
                live.view.active = max(0, live.view.active - 1)
            self.send(nid, "cancel", (aid, "superseded"))
        await self.advance(task["job_id"])

    async def fail(
        self,
        attempt_id: str,
        code: str,
        detail: str,
        *,
        outcome: str = "failed",
        usage=None,
        final: bool = False,
        count_qos: bool = True,
    ) -> None:
        async with self.pool.acquire() as conn, conn.transaction():
            att = await conn.fetchrow("SELECT * FROM task_attempts WHERE id=$1 FOR UPDATE", uuid.UUID(attempt_id))
            if att is None or att["outcome"] != "active":
                return
            task = await conn.fetchrow("SELECT * FROM tasks WHERE id=$1 FOR UPDATE", att["task_id"])
            outcome = "timeout" if code in ("timeout", "no_ack", "lease_expired", "exec_deadline") else outcome
            released = code == "released" and att["executor"] == "node"  # a stopping node handed the attempt back
            if released:
                outcome, count_qos = "cancelled", False
                if live := self.nodes.get(str(att["node_id"])):
                    live.view.paused = True  # only a stopping node releases: send it nothing more
            await conn.execute(
                """UPDATE task_attempts SET outcome=$2, error_code=$3, finished_at=now(),
                validation_errors=$4, duration_ms=COALESCE($5, duration_ms) WHERE id=$1""",
                att["id"],
                outcome,
                code,
                {"detail": detail[:500]},
                getattr(usage, "duration_ms", None),
            )
            others = await conn.fetchval(
                "SELECT count(*) FROM task_attempts WHERE task_id=$1 AND outcome='active'", task["id"]
            )
            if task["status"] in TERMINAL or others:
                return
            status, hold, excluded, force_local = "ready", None, list(task["excluded_nodes"]), task["force_local"]
            if att["node_id"] and not released:
                excluded.append(att["node_id"])
            if task["kind"] == "internal":
                tries = await conn.fetchval("SELECT count(*) FROM task_attempts WHERE task_id=$1", task["id"])
                if final or tries >= 3:
                    status = "dead"
                else:
                    hold = utcnow() + dt.timedelta(seconds=10 * tries)
            elif final:
                status = "dead"
            elif released:
                # No retry is used up and nothing counts against the node (spec 01 §13.5).
                await conn.execute(
                    "UPDATE tasks SET fog_attempts = GREATEST(0, fog_attempts - 1) WHERE id=$1", task["id"]
                )
            elif code in DOCUMENT_ERRORS:
                # A file problem must be confirmed by a second executor before the job fails (spec 01 §16.3).
                confirmed = await conn.fetchval(
                    """SELECT count(*) FROM task_attempts WHERE task_id=$1
                    AND error_code=$2""",
                    task["id"],
                    code,
                )
                status = "dead" if confirmed >= 2 or not self._another_ingest_node(excluded) else "ready"
            elif att["executor"] == "node":
                if task["fog_attempts"] < self.settings.max_attempts and not force_local:
                    hold = utcnow() + dt.timedelta(
                        seconds=min(30, 2 * 2 ** (task["fog_attempts"] - 1)) * random.uniform(0.8, 1.2)
                    )
                elif self._local_allowed(task["type"]):
                    force_local = True
                else:
                    status = "dead"
            elif att["executor"] == "local":
                if task["local_attempts"] < self.settings.local_max_attempts:
                    hold = utcnow() + dt.timedelta(seconds=2 * task["local_attempts"])
                else:
                    status = "dead"
            await conn.execute(
                """UPDATE tasks SET status=$2, hold_until=$3, excluded_nodes=$4, force_local=$5,
                last_error=$6, ready_at=CASE WHEN $2='ready' THEN now() ELSE ready_at END,
                finished_at=CASE WHEN $2='dead' THEN now() ELSE NULL END WHERE id=$1""",
                task["id"],
                status,
                hold,
                excluded,
                force_local,
                f"{code}: {detail}"[:500],
            )
        if count_qos:
            self._record(att, task, outcome, None, None)
        elif att["node_id"] and (live := self.nodes.get(str(att["node_id"]))):
            live.view.active = max(0, live.view.active - 1)
        if status == "dead":
            log.warning("task %s (%s) dead: %s", task["id"], task["type"], code)
        await self.advance(task["job_id"])

    def _another_ingest_node(self, excluded: list) -> bool:
        ex = {str(e) for e in excluded}
        return any(
            n.status == "active"
            and n.view.trust_tier == "trusted"
            and n.view.id not in ex
            and qos.supports(n.view, qos.TaskView(id="", type="ingest", work_units=1))
            for n in self.nodes.values()
        )

    def _record(self, att, task, outcome: str, duration_ms: int | None, output: dict | None) -> None:
        if not att["node_id"]:
            return
        live = self.nodes.get(str(att["node_id"]))
        if live is None:
            return
        live.view.active = max(0, live.view.active - 1)
        evidence = None
        if output and task["type"].startswith("extract"):
            kept = sum(len(s["skill_mentions"]) for s in output["segments"])
            dropped = sum(s["dropped_mentions"] for s in output["segments"])
            evidence = kept / (kept + dropped) if kept + dropped else None
        live.view.type_stats(task["type"]).record(
            outcome, duration_ms=duration_ms, work_units=task["est_work_units"], evidence_ratio=evidence
        )
        self._dirty.add((live.view.id, task["type"]))

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(5)
            await self._flush_stats()

    async def _flush_stats(self) -> None:
        dirty, self._dirty = self._dirty, set()
        if time.time() - self._scored_at > 30 or self.stopping:
            self._scored_at = time.time()
            await self._flush_scores()
        if not dirty:
            return
        async with self.pool.acquire() as conn:
            for node_id, ttype in dirty:
                live = self.nodes.get(node_id)
                if live:
                    st = vars(live.view.type_stats(ttype)).copy()
                    await conn.execute(
                        """INSERT INTO node_stats(node_id, task_type, stats) VALUES($1,$2,$3)
                        ON CONFLICT (node_id, task_type) DO UPDATE SET stats=EXCLUDED.stats, updated_at=now()""",
                        uuid.UUID(node_id),
                        ttype,
                        st,
                    )

    async def _flush_scores(self) -> None:
        """Each known laptop's presence and scores, for the admin app (qos.node_scores)."""
        views = [live.view for live in self.nodes.values()]
        if not views:
            return
        async with self.pool.acquire() as conn:
            for v in views:
                await conn.execute(
                    "UPDATE nodes SET presence=$2, scores=$3, scored_at=now() WHERE id=$1",
                    uuid.UUID(v.id),
                    vars(v.presence).copy(),
                    qos.node_scores(v, views),
                )

    # ── leases and liveness ───────────────────────────────────────────
    async def _lease_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                async with self.pool.acquire() as conn:
                    rows = await conn.fetch("""SELECT id, node_id, acked_at, ack_deadline, lease_expires_at, exec_deadline
                        FROM task_attempts WHERE outcome='active' AND executor='node' AND (
                          (acked_at IS NULL AND ack_deadline < now()) OR lease_expires_at < now() OR exec_deadline < now())""")
                for r in rows:
                    reason = (
                        "no_ack"
                        if r["acked_at"] is None and r["ack_deadline"] < utcnow()
                        else "exec_deadline"
                        if r["exec_deadline"] < utcnow()
                        else "lease_expired"
                    )
                    if r["node_id"]:
                        self.send(str(r["node_id"]), "cancel", (str(r["id"]), reason))
                    await self.fail(str(r["id"]), reason, reason)
                # Local and internal attempts no process runs: another orchestrator's that stopped after this one's
                # _recover (a revision swap overlaps the two). Their tasks would stay 'running' for good.
                async with self.pool.acquire() as conn:
                    orphans = await conn.fetch(
                        """SELECT id FROM task_attempts WHERE outcome='active'
                        AND executor IN ('internal','local') AND assigned_at < now() - interval '30 seconds'
                        AND NOT (id::text = ANY($1::text[]))""",
                        list(self._mine),
                    )
                for r in orphans:
                    log.warning("attempt %s is no process's: its task runs again", r["id"])
                    async with self.pool.acquire() as conn:  # no retry used up, as at a restart (_recover)
                        await conn.execute(
                            """UPDATE tasks SET local_attempts = GREATEST(local_attempts - 1, 0)
                            WHERE id = (SELECT task_id FROM task_attempts WHERE id = $1 AND executor = 'local')""",
                            r["id"],
                        )
                    await self.fail(
                        str(r["id"]), "orchestrator_restart", "orphaned by another orchestrator", count_qos=False
                    )
            except Exception:
                log.exception("lease loop failed")

    async def _liveness_loop(self) -> None:
        hb = self.settings.heartbeat_interval_s
        while True:
            await asyncio.sleep(hb)
            now = time.time()
            for live in self.nodes.values():
                age = now - live.last_seen
                if not live.closed:
                    live.view.expected_heartbeats += 1
                new = "offline" if age > 6 * hb else "suspect" if age > 3 * hb or live.closed else "active"
                if new != live.status and live.status in ("active", "suspect", "offline"):
                    live.status = new
                    log.info("node %s → %s", live.view.id, new)

    # ── node messages ─────────────────────────────────────────────────
    def send(self, node_id: str | None, kind: str, payload) -> bool:
        live = self.nodes.get(str(node_id)) if node_id else None
        if live is None or live.status == "offline":
            return False
        live.queue.put_nowait((kind, payload))
        return True

    async def heartbeat(self, node_id: str, in_flight: list[str]) -> None:
        live = self.nodes.get(node_id)
        if live is None:
            return
        now = time.time()
        if live.hb_times:
            intervals = [b - a for a, b in zip(list(live.hb_times), list(live.hb_times)[1:])] or [
                self.settings.heartbeat_interval_s
            ]
            mean = sum(intervals) / len(intervals)
            live.view.heartbeat_jitter = (
                sum((i - mean) ** 2 for i in intervals) / len(intervals)
            ) ** 0.5 / self.settings.heartbeat_interval_s
        live.hb_times.append(now)
        live.last_seen = now
        if now - live.db_seen > 30:  # the admin app reads connected laptops from the database
            live.db_seen = now
            async with self.pool.acquire() as conn:
                await conn.execute("UPDATE nodes SET last_seen_at=now() WHERE id=$1", uuid.UUID(node_id))
        live.view.received_heartbeats += 1
        if live.status in ("suspect", "offline") and not live.closed:
            live.status = "active"
        if in_flight:
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """UPDATE task_attempts SET lease_expires_at = now() + make_interval(secs => $3)
                    WHERE id = ANY($1::uuid[]) AND node_id=$2 AND outcome='active'""",
                    [uuid.UUID(a) for a in in_flight],
                    uuid.UUID(node_id),
                    3 * self.settings.heartbeat_interval_s,
                )

    async def ack(self, node_id: str, attempt_id: str) -> None:
        async with self.pool.acquire() as conn:
            task_id = await conn.fetchval(
                """UPDATE task_attempts SET acked_at=now() WHERE id=$1 AND node_id=$2
                AND outcome='active' RETURNING task_id""",
                uuid.UUID(attempt_id),
                uuid.UUID(node_id),
            )
            if task_id:
                await conn.execute("UPDATE tasks SET status='running' WHERE id=$1 AND status='leased'", task_id)
