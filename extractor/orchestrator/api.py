"""HTTP API (spec 01 §17): job submission and status for API clients, plus admin endpoints."""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import secrets
import time
import uuid

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from core.text.file_type import TEXT, detect_file_type, plain_text
from orchestrator import pipeline, qos, skill_links
from orchestrator.runtime import App

log = logging.getLogger("api")
# An enrollment token is one-time and only its hash is stored; an invite handed over in person may wait two weeks.
MAX_ENROLLMENT_TTL_S = 14 * 86400


class ReextractBatch(BaseModel):
    job_ids: list[uuid.UUID] = Field(..., min_length=1, max_length=500)
    requested_by: str = Field(..., min_length=3, max_length=320)


def build_api(app: App) -> FastAPI:
    api = FastAPI(title="resume_extractor orchestrator", version="0.1.0")
    settings = app.settings

    def require_key(authorization: str | None = Header(default=None)) -> None:
        expected = getattr(settings, "api_key", "")
        # Constant-time, so response timing says nothing about how much of a guessed key was right.
        if expected and not secrets.compare_digest((authorization or "").encode(), f"Bearer {expected}".encode()):
            raise HTTPException(401, "invalid API key")

    # Every call, for the Requests tab: the route (not its ids), who called (X-Caller, else the address), the status and
    # how long it took. The dashboard's own polling and health checks are marked routine, so the page can hide them.
    POLLING = (
        "/readyz",
        "/admin/nodes",
        "/admin/overview",
        "/admin/decisions",
        "/admin/traffic",
        "/admin/scoring",
        "/healthz",
    )

    @api.middleware("http")
    async def record(request: Request, call_next):
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            path = getattr(route, "path", None) or request.url.path
            if path != "/admin/traffic":
                caller = request.headers.get("x-caller") or (request.client.host if request.client else "?")
                size = int(request.headers.get("content-length") or 0) or None
                app.traffic.note(
                    "in",
                    "http",
                    caller,
                    f"{request.method} {path}",
                    status=status,
                    ms=(time.perf_counter() - started) * 1000,
                    size=size,
                    routine=request.method == "GET" and path in POLLING,
                )

    @api.get("/healthz")
    async def healthz():
        return {"ok": True}

    @api.get("/readyz")
    async def readyz():
        from orchestrator.ontology import index_status

        status = await index_status(app.pool, settings.embed_model)
        return {
            "ready": status["ready"],
            "ontology": status,
            "nodes": sum(1 for n in app.nodes.values() if n.status == "active"),
            "mode": settings.mode,
            "release": settings.fog_build or None,
            "worker_version": settings.worker_version or None,
        }

    @api.post("/v1/jobs", status_code=202, dependencies=[Depends(require_key)])
    async def submit(
        file: UploadFile = File(...),
        priority: int = Form(5),
        profile: str = Form("staged"),
        client_ref: str | None = Form(None),
        source: str = Form("api"),
    ):
        """A CV (profile staged or one_shot), or a job posting or PFE book (profile offers: PDF, DOCX, or pasted text
        as a text/plain file)."""
        limit = pipeline.max_file_bytes(settings, profile)
        data = await file.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(413, "file exceeds the size limit")
        kind = detect_file_type(data)
        if kind is None and profile == "offers" and plain_text(data):
            kind = TEXT
        if kind is None:
            raise HTTPException(400, "unsupported_file_type")
        profile = profile if profile in ("staged", "one_shot", "offers") else "staged"
        source = source if source in ("api", "recruit") else "api"
        job_id = uuid.uuid4()
        key = f"quarantine/{job_id}.{kind.extension}"
        await app.blobs.put(key, data)
        async with app.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO jobs(id, source, client_ref, status, profile, priority, pipeline_version,
                source_sha256, blob_key, content_type, size_bytes, deadline_at)
                VALUES($1,$11,$2,'queued',$3,$4,$5,$6,$7,$8,$9,$10)""",
                job_id,
                client_ref,
                profile,
                max(0, min(9, priority)),
                settings.pipeline_version,
                hashlib.sha256(data).hexdigest(),
                key,
                kind.mime,
                len(data),
                dt.datetime.now(dt.UTC) + dt.timedelta(seconds=pipeline.job_deadline_s(settings, profile)),
                source,
            )
        await app.advance(job_id)
        skill_links.on_upload(app, profile)
        # Submitted over HTTP, not through the queue: a message holds the job so a scaled-to-zero app stays up until
        # it settles (a PFE book read into offers can take longer than the scale-down's cooldown).
        if settings.inbox_hold_until_settled and getattr(app, "inbox", None):
            try:
                await app.inbox.enqueue_resume(job_id)
            except Exception:  # the job runs anyway; it may just stop if the app scales down
                log.warning("job %s: no hold message (queue unavailable)", job_id, exc_info=True)
        return {"job_id": str(job_id), "status": "queued"}

    @api.get("/v1/jobs/{job_id}", dependencies=[Depends(require_key)])
    async def status(job_id: uuid.UUID):
        async with app.pool.acquire() as conn:
            job = await conn.fetchrow("SELECT * FROM jobs WHERE id=$1", job_id)
            if job is None:
                raise HTTPException(404, "not found")
            tasks = await conn.fetch(
                """SELECT t.type, t.segment_id, t.status, a.executor, a.node_id, a.duration_ms
                FROM tasks t LEFT JOIN LATERAL (SELECT executor, node_id, duration_ms FROM task_attempts
                WHERE task_id=t.id ORDER BY assigned_at DESC LIMIT 1) a ON true WHERE t.job_id=$1 ORDER BY t.created_at""",
                job_id,
            )
        return {
            "id": str(job["id"]),
            "status": job["status"],
            "phase": job["phase"],
            "error": {"code": job["error_code"], "detail": job["error_detail"]} if job["error_code"] else None,
            "created_at": job["created_at"],
            "started_at": job["started_at"],
            "completed_at": job["completed_at"],
            "tasks": [
                {
                    "type": t["type"],
                    "segment": t["segment_id"],
                    "status": t["status"],
                    "executor": t["executor"],
                    "node": str(t["node_id"])[:8] if t["node_id"] else None,
                    "ms": t["duration_ms"],
                }
                for t in tasks
            ],
        }

    @api.delete("/v1/jobs/{job_id}", status_code=204, dependencies=[Depends(require_key)])
    async def erase(job_id: uuid.UUID):
        """Cancels the job if active, then erases it: file, rows, embeddings (spec 01 §17). A job submitted over HTTP
        has no site to send an `erase` message: a recruiter deleting a document still being read comes here."""
        await app.erase_job(job_id)

    @api.get("/v1/jobs/{job_id}/result", dependencies=[Depends(require_key)])
    async def result(job_id: uuid.UUID):
        async with app.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT profile FROM profiles WHERE job_id=$1", job_id)
        if row is None:
            raise HTTPException(409, "not completed")
        return JSONResponse(row["profile"])

    @api.get("/v1/jobs/{job_id}/export/talentmatch", dependencies=[Depends(require_key)])
    async def export_talentmatch(job_id: uuid.UUID):
        from orchestrator.export import talentmatch_export

        async with app.pool.acquire() as conn:
            try:
                return JSONResponse(await talentmatch_export(app, conn, job_id))
            except LookupError as exc:
                raise HTTPException(409, str(exc)) from exc

    @api.post("/admin/enrollment-tokens", dependencies=[Depends(require_key)])
    async def enrollment_token(
        display_name: str = Form(...),
        trust_tier: str = Form("trusted"),
        region: str = Form("tn"),
        ttl_s: int = Form(3600),
    ):
        ttl_s = max(60, min(ttl_s, MAX_ENROLLMENT_TTL_S))
        token = secrets.token_urlsafe(24)
        async with app.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO enrollment_tokens(id, token_hash, trust_tier, region, display_name, created_by,
                expires_at) VALUES($1,$2,$3,$4,$5,'admin',$6)""",
                uuid.uuid4(),
                hashlib.sha256(token.encode()).digest(),
                trust_tier,
                region,
                display_name,
                dt.datetime.now(dt.UTC) + dt.timedelta(seconds=ttl_s),
            )
        return {"token": token, "expires_in_s": ttl_s}

    @api.get("/admin/nodes", dependencies=[Depends(require_key)])
    async def nodes():
        out = []
        for live in app.nodes.values():
            v = live.view
            caps = v.capabilities
            out.append(
                {
                    "id": v.id,
                    "name": live.name,
                    "status": live.status,
                    "tier": v.trust_tier,
                    "active": v.active,
                    "max_concurrency": v.max_concurrency,
                    "rtt_ms": round(v.rtt_ms, 1),
                    "paused": v.paused,
                    "battery": None if v.battery_level is None else {"level": v.battery_level, "charging": v.charging},
                    "util": round(v.util, 2),
                    "task_types": caps.get("task_types", []),
                    "model": caps.get("llm") or caps.get("embedder"),
                    "hardware": caps.get("hardware"),
                    "excluded": caps.get("outdated") or caps.get("no_llm") or caps.get("no_embedding"),
                    "release": caps.get("release") or None,
                    "worker_version": caps.get("worker_version") or None,
                    "outdated": bool(caps.get("outdated")),
                    "scores": qos.node_scores(v, [n.view for n in app.nodes.values()]),
                    "stats": {
                        t: {
                            "reliability": round(s.reliability, 3),
                            "throughput": s.throughput,
                            "assignments": s.assignments,
                            "consecutive_failures": s.consecutive_failures,
                            "cooldown": bool(s.cooldown_until and s.cooldown_until > dt.datetime.now().timestamp()),
                        }
                        for t, s in v.stats.items()
                    },
                }
            )
        return out

    @api.get("/admin/traffic", dependencies=[Depends(require_key)])
    async def traffic(after: int = 0, limit: int = 600):
        """What came in and went out since event `after` (orchestrator/traffic.py)."""
        return app.traffic.since(after, min(limit, 2000))

    @api.get("/admin/scoring", dependencies=[Depends(require_key)])
    async def scoring():
        """How a laptop is chosen for a task (orchestrator/qos.py), with the numbers this orchestrator runs on."""
        return {
            "weights": qos.WEIGHTS,
            "prior_weight": qos.PRIOR_WEIGHT,
            "half_life_s": qos.HALF_LIFE_S,
            "quant_speed": qos.QUANT_SPEED,
            "explore_c": settings.explore_c,
            "affinity_bonus": settings.affinity_bonus,
            "min_battery": 30.0,
            "hedge_types": [t.strip() for t in settings.hedge_types.split(",") if t.strip()],
            "hedge_min_s": settings.hedge_min_s,
            "max_attempts": settings.max_attempts,
            "classes": {
                t: qos.weight_class(t)
                for t in (
                    "ingest",
                    "segment",
                    "one_shot",
                    "extract.experience",
                    "link_skills",
                    "summarize.profile",
                    "review",
                    "cleanup",
                    "place",
                    "merge",
                    "embed.segment",
                    "link_embed",
                )
            },
        }

    @api.get("/admin/decisions", dependencies=[Depends(require_key)])
    async def decisions(limit: int = 50):
        return list(app.decisions)[-limit:]

    @api.get("/admin/jobs", dependencies=[Depends(require_key)])
    async def admin_jobs(status: str = "stalled", limit: int = 100):
        """Jobs by status; `stalled` lists the ones parked after repeated failures on our side."""
        async with app.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id, source, status, phase, error_code, error_detail, system_retries,
                created_at, updated_at FROM jobs WHERE status=$1 ORDER BY updated_at DESC LIMIT $2""",
                status,
                min(limit, 500),
            )
        return [dict(r) | {"id": str(r["id"])} for r in rows]

    @api.post("/admin/jobs/{job_id}/retry", dependencies=[Depends(require_key)])
    async def admin_retry_job(job_id: uuid.UUID):
        """Resume a stalled job once its cause is fixed."""
        if not await app.retry_job(job_id):
            raise HTTPException(409, "only a stalled job can be retried")
        return {"job_id": str(job_id), "status": "running"}

    @api.post("/admin/jobs/reextract", dependencies=[Depends(require_key)])
    async def admin_reextract_jobs(body: ReextractBatch):
        """Read several CVs again (the owner's "re-extract all"), behind new uploads. The admin app checks the owner."""
        counts = await app.reextract_jobs(body.job_ids, body.requested_by.strip().lower())
        return {"started": counts.get("started", 0), "skipped": {k: v for k, v in counts.items() if k != "started"}}

    @api.post("/admin/jobs/{job_id}/reextract", dependencies=[Depends(require_key)])
    async def admin_reextract_job(job_id: uuid.UUID, requested_by: str = Form(..., min_length=3, max_length=320)):
        """Read a finished or refused CV again from its stored file, skipping the "not a resume" gate. Only the
        owner may ask: the admin app checks that before calling (OWNER_EMAIL), and names them here for the log."""
        reason = await app.reextract_job(job_id, requested_by.strip().lower())
        messages = {
            "not_found": (404, "no such CV job"),
            "busy": (409, "this CV is being read right now"),
            "no_clean_file": (409, "this CV never passed the virus scan: there is no file to read again"),
            "file_gone": (410, "the stored file of this CV is no longer kept"),
        }
        if reason:
            status, text = messages[reason]
            raise HTTPException(status, text)
        return {"job_id": str(job_id), "status": "running"}

    @api.post("/admin/skill-links/propose", dependencies=[Depends(require_key)])
    async def admin_propose_skill_links(limit: int = 40):
        """A skill-links run (orchestrator/skill_links.py): new tools and groups, broader links, implies links, each
        approved as proposed (SKILL_LINKS_AUTO_APPROVE) or reviewed by a second call. Runs in the background, one run
        at a time (the extractor also starts one itself): the admin page shows them as they come."""
        if not await skill_links.start(app, limit, "admin"):
            return {"started": False, "reason": "a run is going on"}
        return {"started": True}

    @api.get("/admin/overview", dependencies=[Depends(require_key)])
    async def admin_overview():
        """The queue and the health of the system, for the admin app (orchestrator/admin.py)."""
        from orchestrator.admin import overview

        return await overview(app)

    # The admin app's email allowlist (it also always allows its ADMIN_BOOTSTRAP_EMAILS).
    @api.get("/admin/admins", dependencies=[Depends(require_key)])
    async def list_admins():
        async with app.pool.acquire() as conn:
            rows = await conn.fetch("SELECT email, added_by, added_at FROM admin_users ORDER BY email")
        return [dict(r) for r in rows]

    @api.get("/admin/admins/check", dependencies=[Depends(require_key)])
    async def check_admin(email: str):
        from orchestrator.admin import normalize_email

        try:
            email = normalize_email(email)
        except ValueError:
            return {"allowed": False}
        async with app.pool.acquire() as conn:
            return {"allowed": bool(await conn.fetchval("SELECT 1 FROM admin_users WHERE email=$1", email))}

    @api.post("/admin/admins", status_code=201, dependencies=[Depends(require_key)])
    async def add_admin(email: str = Form(...), added_by: str = Form(...)):
        from orchestrator.admin import normalize_email

        try:
            email = normalize_email(email)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        async with app.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO admin_users(email, added_by) VALUES($1,$2)
                ON CONFLICT (email) DO NOTHING""",
                email,
                added_by[:254],
            )
        return {"email": email}

    @api.delete("/admin/admins/{email}", dependencies=[Depends(require_key)])
    async def remove_admin(email: str):
        async with app.pool.acquire() as conn:
            done = await conn.execute("DELETE FROM admin_users WHERE email=$1", email.strip().lower())
        if done.endswith(" 0"):
            raise HTTPException(404, "not in the list")
        return {"removed": email.strip().lower()}

    @api.post("/admin/nodes/{node_id}/revoke", dependencies=[Depends(require_key)])
    async def revoke(node_id: uuid.UUID):
        async with app.pool.acquire() as conn:
            await conn.execute("UPDATE nodes SET status='revoked', status_reason='admin' WHERE id=$1", node_id)
        live = app.nodes.get(str(node_id))
        if live:
            live.status = "revoked"
            live.queue.put_nowait(("abort", None))
        return {"revoked": str(node_id)}

    return api
