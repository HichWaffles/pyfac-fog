"""What the admin app (admin/) shows: the queue and the health of the system, in one call, plus the admin email
allowlist. Counts, ages, statuses and error codes only: never CV content, file names or who a job belongs to."""

from __future__ import annotations

import asyncio
import datetime as dt
import time

import httpx

from orchestrator import clamav
from orchestrator.maintenance import queued_message_count
from orchestrator.ontology import index_status
from orchestrator.pipeline import STUDENT_FAILURES

ACTIVE_TASKS = ("pending", "ready", "leased", "running")


def _age_s(ts: dt.datetime | None) -> float | None:
    return round((dt.datetime.now(dt.UTC) - ts).total_seconds()) if ts else None


async def _timed(coro, timeout_s: float = 4.0):
    """(result, milliseconds) of a health probe, or (exception text, milliseconds) when it fails or times out."""
    started = time.perf_counter()
    try:
        result = await asyncio.wait_for(coro, timeout_s)
        return result, round((time.perf_counter() - started) * 1000)
    except Exception as exc:  # a probe never breaks the page
        return f"{type(exc).__name__}: {exc}"[:160], round((time.perf_counter() - started) * 1000)


async def _ollama_models(url: str) -> set[str]:
    async with httpx.AsyncClient(base_url=url.rstrip("/"), timeout=3) as http:
        r = await http.get("/api/tags")
        r.raise_for_status()
        return {m["name"] for m in r.json().get("models", [])}


async def _openai_ok(base_url: str, key: str) -> bool:
    async with httpx.AsyncClient(
        base_url=base_url.rstrip("/"), timeout=3, headers={"Authorization": f"Bearer {key}", "api-key": key}
    ) as http:
        return (await http.get("/models")).status_code == 200


async def _queue_count(settings, name: str) -> int | None:
    return await queued_message_count(settings.model_copy(update={"inbox_queue": name}))


def _model_present(models: set[str], model: str) -> bool:
    return model in models or f"{model}:latest" in models


async def health(app) -> dict:
    s = app.settings
    checks: dict[str, dict] = {}

    async def db():
        async with app.pool.acquire() as conn:
            return await conn.fetchval("SELECT 1") == 1

    ok, ms = await _timed(db())
    checks["database"] = {"ok": ok is True, "ms": ms, "detail": None if ok is True else ok}

    embed_backend = s.embed_backend or s.llm_backend
    ollama = None
    if "ollama" in (s.llm_backend, embed_backend):
        ollama, ms = await _timed(_ollama_models(s.ollama_url))
        if not isinstance(ollama, set):
            checks["ollama"] = {"ok": False, "ms": ms, "detail": ollama}
            ollama = None
    if s.llm_backend == "ollama":
        present = ollama is not None and _model_present(ollama, s.llm_model)
        checks["llm"] = {
            "ok": present,
            "model": s.llm_model,
            "backend": "ollama",
            "detail": None if present else "model not pulled" if ollama is not None else "Ollama unreachable",
        }
    else:
        ok, ms = await _timed(_openai_ok(s.llm_base_url, s.llm_api_key))
        checks["llm"] = {
            "ok": ok is True,
            "ms": ms,
            "model": s.llm_model,
            "backend": "openai",
            "detail": None if ok is True else ok or "endpoint refused",
        }
        # The endpoint answering isn't enough: if the latest real call failed, the model isn't usable. (Shown in the
        # admin app only; the container's probes use /healthz.)
        failure = getattr(app.llm, "last_failure", None)
        if ok is True and failure and failure[0] > getattr(app.llm, "last_success", 0.0):
            checks["llm"].update(ok=False, detail=f"the latest call failed ({failure[1]})")
    if embed_backend == "ollama":
        present = ollama is not None and _model_present(ollama, s.embed_model)
        checks["embeddings"] = {
            "ok": present,
            "model": s.embed_model,
            "backend": "ollama",
            "detail": None if present else "model not pulled" if ollama is not None else "Ollama unreachable",
        }
    else:
        ok, ms = await _timed(_openai_ok(s.embed_base_url or s.llm_base_url, s.embed_api_key or s.llm_api_key))
        checks["embeddings"] = {
            "ok": ok is True,
            "ms": ms,
            "model": s.embed_model,
            "backend": "openai",
            "detail": None if ok is True else ok or "endpoint refused",
        }
    if s.scan_mode == "clamd":
        ok, ms = await _timed(clamav.ping(s.clamd_host, s.clamd_port))
        checks["clamav"] = {
            "ok": ok is True,
            "ms": ms,
            "detail": None if ok is True else "no PONG (starting, or down)" if ok is False else ok,
        }
    else:
        checks["clamav"] = {"ok": False, "detail": "scanning is off (dev only)"}
    onto, ms = await _timed(index_status(app.pool, s.embed_model))
    checks["ontology"] = (
        {
            "ok": bool(onto.get("ready")),
            "ms": ms,
            "detail": None if onto.get("ready") else "index not ready",
            "revision": onto.get("revision"),
        }
        if isinstance(onto, dict)
        else {"ok": False, "ms": ms, "detail": onto}
    )
    return checks


async def overview(app) -> dict:
    s = app.settings
    async with app.pool.acquire() as conn:
        status = {
            r["status"]: r["n"]
            for r in await conn.fetch(
                "SELECT status, count(*) AS n FROM jobs WHERE profile NOT IN ('relink', 'offers') GROUP BY status"
            )
        }
        oldest = await conn.fetchrow("""SELECT min(created_at) FILTER (WHERE status='queued') AS queued,
            min(created_at) FILTER (WHERE status='running') AS running FROM jobs WHERE profile NOT IN ('relink', 'offers')""")
        day = await conn.fetchrow("""SELECT count(*) FILTER (WHERE status='completed') AS completed,
            count(*) FILTER (WHERE status='failed') AS failed,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM completed_at - created_at))
              FILTER (WHERE status='completed') AS median_s,
            count(*) FILTER (WHERE status='completed' AND completed_at > now() - interval '1 hour') AS last_hour
            FROM jobs WHERE profile NOT IN ('relink', 'offers') AND completed_at > now() - interval '24 hours'""")
        # `student`: the document is the problem and the student is told (pipeline.STUDENT_FAILURES); else it is ours.
        failures = [
            dict(r) | {"student": r["code"] in STUDENT_FAILURES}
            for r in await conn.fetch(
                """SELECT coalesce(error_code, 'unknown') AS code, count(*) AS n FROM jobs
            WHERE status IN ('failed', 'stalled') AND profile <> 'offers' AND updated_at > now() - interval '7 days'
            GROUP BY 1 ORDER BY 2 DESC"""
            )
        ]
        tasks = [
            dict(r)
            for r in await conn.fetch(
                """SELECT split_part(type, '.', 1) AS type, status, count(*) AS n,
            min(created_at) AS oldest FROM tasks WHERE status = ANY($1::text[]) GROUP BY 1, 2 ORDER BY 1, 2""",
                list(ACTIVE_TASKS),
            )
        ]
        relinks = await conn.fetchval(
            "SELECT count(*) FROM jobs WHERE profile='relink' AND status IN ('queued','running')"
        )
        outbox = await conn.fetchrow("""SELECT count(*) AS pending, min(next_at) AS oldest, max(attempts) AS max_attempts
            FROM webhook_outbox WHERE delivered_at IS NULL""")
        node_rows = await conn.fetch("""SELECT id, display_name, trust_tier, status, agent_version, capabilities,
            last_seen_at, enrolled_at FROM nodes ORDER BY status = 'revoked', display_name""")
    inbox, _ = await _timed(_queue_count(s, s.inbox_queue))
    poison, _ = await _timed(_queue_count(s, s.inbox_poison_queue))
    nodes = []
    for r in node_rows:
        live = app.nodes.get(str(r["id"]))
        caps = r["capabilities"] or {}
        nodes.append(
            {
                "id": str(r["id"]),
                "name": r["display_name"],
                "tier": r["trust_tier"],
                "status": live.status if live else r["status"],
                "connected": bool(live and not live.closed),
                "active": live.view.active if live else 0,
                "agent_version": r["agent_version"],
                "task_types": caps.get("task_types") or [],
                "power": caps.get("power"),
                "last_seen_s": _age_s(r["last_seen_at"]),
                "enrolled_at": r["enrolled_at"].isoformat(),
            }
        )
    return {
        "mode": s.mode,
        "pipeline_version": s.pipeline_version,
        "release": s.fog_build or None,
        "worker_version": s.worker_version or None,
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "workers_available": app.workers_available(),
        "jobs": {
            "by_status": status,
            "oldest_queued_s": _age_s(oldest["queued"]),
            "oldest_running_s": _age_s(oldest["running"]),
            "relinks_active": relinks,
            "last_24h": {
                "completed": day["completed"],
                "failed": day["failed"],
                "last_hour": day["last_hour"],
                "median_minutes": round(day["median_s"] / 60, 1) if day["median_s"] else None,
            },
            "failures_7d": failures,
        },
        "tasks": [
            {"type": t["type"], "status": t["status"], "count": t["n"], "oldest_s": _age_s(t["oldest"])} for t in tasks
        ],
        "inbox": {
            "queued": inbox if isinstance(inbox, int) or inbox is None else None,
            "poison": poison if isinstance(poison, int) or poison is None else None,
            "backend": s.inbox_backend,
        },
        "webhooks": {
            "pending": outbox["pending"],
            "oldest_s": _age_s(outbox["oldest"]),
            "max_attempts": outbox["max_attempts"],
        },
        "nodes": nodes,
        "health": await health(app),
    }


async def ensure_admin_role(pool, password: str, role: str = "pyfac_admin") -> None:
    """Gives a login role made by a migration (pyfac_admin, 0008; pyfac_data_api, 0009; pyfac_retrieval, 0011) its
    password. Hex only: it is spliced into the statement, which cannot take a parameter."""
    import re

    if role not in ("pyfac_admin", "pyfac_data_api", "pyfac_retrieval"):
        raise ValueError(f"unknown role {role!r}")
    if not re.fullmatch(r"[0-9a-f]{32,128}", password):
        raise ValueError("the role's password must be 32-128 hex characters (openssl rand -hex 24)")
    async with pool.acquire() as conn:
        await conn.execute(f"ALTER ROLE {role} LOGIN PASSWORD '{password}'")


# What the data API's search may read of the pyfac site's student tables (same database, schema pyfac, owned by
# pyfac_site): who each student is, nothing else. Column grants, not a view, so the site's own migrations never trip on
# a dependent object.
STUDENT_SEARCH_GRANTS = (
    "GRANT USAGE ON SCHEMA pyfac TO pyfac_data_api",
    "GRANT SELECT (id, email, name) ON pyfac.users TO pyfac_data_api",
    "GRANT SELECT (user_id, first_name, last_name) ON pyfac.attendee_profiles TO pyfac_data_api",
)

# What pyfac-retrieval shows recruiters of a student in their pool, besides the CV: who they are and the profile they
# confirmed on the site (school, status, links).
STUDENT_RECRUIT_GRANTS = (
    "GRANT USAGE ON SCHEMA pyfac TO pyfac_retrieval",
    "GRANT SELECT (id, email, name) ON pyfac.users TO pyfac_retrieval",
    "GRANT SELECT (user_id, first_name, last_name, academic_status, establishment, establishment_other, github_url, "
    "linkedin_url) ON pyfac.attendee_profiles TO pyfac_retrieval",
)

# Which sponsors a student's relevant sponsors are drawn from (this edition's published ones) and their logo and site.
SPONSOR_RECRUIT_GRANTS = (
    "GRANT USAGE ON SCHEMA pyfac TO pyfac_retrieval",
    "GRANT SELECT (id, edition, published, is_current, logo_url, website) ON pyfac.sponsors TO pyfac_retrieval",
)


ORCHESTRATOR_ROLE = "pyfac_orchestrator"
LOGIN_ROLES = ("pyfac_admin", "pyfac_data_api", "pyfac_retrieval")


async def ensure_orchestrator_role(pool, password: str) -> bool:
    """While the orchestrator still logs in as the server's admin: makes pyfac_orchestrator, the login it runs as
    afterwards (DATABASE_URL switched by infra/switch-orchestrator-db.sh). It owns this database's resume_extractor
    schema and everything in it, may create schemas (migrations), give the three login roles their passwords, and pass
    on what they read of the site's pyfac tables; it is not a server admin. Run after the migrations, so it owns all of
    them. False when already logged in as it (nothing to hand over)."""
    import re

    if not re.fullmatch(r"[0-9a-f]{32,128}", password):
        raise ValueError("the role's password must be 32-128 hex characters (openssl rand -hex 24)")
    role = ORCHESTRATOR_ROLE
    async with pool.acquire() as conn:
        if await conn.fetchval("SELECT current_user") == role:
            return False
        async with conn.transaction():
            verb = "ALTER" if await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role) else "CREATE"
            await conn.execute(f"{verb} ROLE {role} LOGIN CREATEROLE PASSWORD '{password}'")
            pg16 = int(await conn.fetchval("SHOW server_version_num")) >= 160000
            # To hand objects over, the admin must be able to act as the new owner (not inherit what it has).
            await conn.execute(
                await conn.fetchval(
                    f"SELECT format('GRANT {role} TO %I' || $1, current_user)",
                    " WITH INHERIT FALSE, SET TRUE" if pg16 else "",
                )
            )
            await conn.execute(
                await conn.fetchval(
                    f"SELECT format('GRANT CONNECT, CREATE ON DATABASE %I TO {role}', current_database())"
                )
            )
            mine = (
                "pg_get_userbyid({}) = current_user AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = {} "
                "AND d.deptype IN ('e', 'a', 'i'))"
            )  # not an extension's, nor a table's own sequence
            # The schema goes last: once it is the new owner's, the admin can no longer reach what is in it. Until
            # then the new owner needs CREATE on it to take objects over.
            schema_mine = await conn.fetchval("""SELECT pg_get_userbyid(nspowner) = current_user FROM pg_namespace
                                                 WHERE nspname = 'resume_extractor'""")
            if schema_mine:
                await conn.execute(f"GRANT USAGE, CREATE ON SCHEMA resume_extractor TO {role}")
            statements = await conn.fetch(f"""
                SELECT format('ALTER %s %I.%I OWNER TO {role}', CASE c.relkind WHEN 'v' THEN 'VIEW'
                         WHEN 'm' THEN 'MATERIALIZED VIEW' WHEN 'S' THEN 'SEQUENCE' WHEN 'f' THEN 'FOREIGN TABLE'
                         ELSE 'TABLE' END, n.nspname, c.relname)
                  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = 'resume_extractor' AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
                   AND {mine.format('c.relowner', 'c.oid')}
                UNION ALL
                SELECT format('ALTER ROUTINE %s OWNER TO {role}', p.oid::regprocedure) FROM pg_proc p
                 WHERE p.pronamespace = 'resume_extractor'::regnamespace AND {mine.format('p.proowner', 'p.oid')}
                UNION ALL
                SELECT format('ALTER TYPE %s OWNER TO {role}', t.oid::regtype) FROM pg_type t
                 WHERE t.typnamespace = 'resume_extractor'::regnamespace AND t.typelem = 0
                   AND (t.typtype IN ('e', 'd', 'r', 'm') OR (t.typtype = 'c' AND
                        (SELECT relkind FROM pg_class WHERE oid = t.typrelid) = 'c'))
                   AND {mine.format('t.typowner', 't.oid')}""")
            for (statement,) in statements:
                await conn.execute(statement)
            if schema_mine:
                await conn.execute(f"ALTER SCHEMA resume_extractor OWNER TO {role}")
            for login in LOGIN_ROLES:
                if pg16 and await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", login):
                    # PostgreSQL 16+: CREATEROLE only reaches roles one has ADMIN OPTION on.
                    await conn.execute(f"GRANT {login} TO {role} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE")
            # What the login roles read of the site's tables, for the orchestrator to pass on at each start.
            if await conn.fetchval("SELECT to_regclass('pyfac.users') IS NOT NULL"):
                for statement in dict.fromkeys(STUDENT_SEARCH_GRANTS + STUDENT_RECRUIT_GRANTS + SPONSOR_RECRUIT_GRANTS):
                    statement = re.sub(r" TO \w+$", f" TO {role} WITH GRANT OPTION", statement)
                    if "pyfac.sponsors" in statement and not await conn.fetchval(
                        "SELECT to_regclass('pyfac.sponsors') IS NOT NULL"
                    ):
                        continue
                    await conn.execute(statement)
    return True


async def grant_student_search(
    pool, statements=STUDENT_SEARCH_GRANTS, tables=("pyfac.users", "pyfac.attendee_profiles")
) -> bool:
    """At each start (the site's tables may come after this database's migrations): lets pyfac_data_api search
    students by their sign-in email and name, and the name on their profile (or another role read what `statements`
    give of `tables`). False when the site's tables aren't in this database (development, tests)."""
    async with pool.acquire() as conn:
        present = await conn.fetchval(
            "SELECT bool_and(to_regclass(t) IS NOT NULL) FROM unnest($1::text[]) t", list(tables)
        )
        if not present:
            return False
        for statement in statements:
            await conn.execute(statement)
    return True


# ClamAV starts with the extractor (scale to zero: at every wake) and loads its signatures for ~15 s: no PONG in that
# window is it starting, not down. The admin app shows it amber, not red, and doesn't count it as a problem.
CLAMAV_STARTUP_S = 180


async def record_health(app, started_at: dt.datetime) -> dict:
    """The orchestrator's own health, for the admin app to read from the database (never polled over HTTP, so
    opening the admin app does not wake a scaled-to-zero extractor). Returns the checks."""
    checks = await health(app)
    clam = checks.get("clamav")
    up_s = (dt.datetime.now(dt.UTC) - started_at).total_seconds()
    if clam and not clam["ok"] and app.settings.scan_mode == "clamd" and up_s < CLAMAV_STARTUP_S:
        clam.update(starting=True, detail="starting: loading its virus signatures (about 15 s after each wake)")
    async with app.pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO health_snapshots(id, mode, pipeline_version, workers_available, checks,
                student_failure_codes, started_at, recorded_at)
            VALUES('orchestrator', $1, $2, $3, $4::jsonb, $5, $6, now())
            ON CONFLICT (id) DO UPDATE SET mode=EXCLUDED.mode, pipeline_version=EXCLUDED.pipeline_version,
                workers_available=EXCLUDED.workers_available, checks=EXCLUDED.checks,
                student_failure_codes=EXCLUDED.student_failure_codes, started_at=EXCLUDED.started_at,
                recorded_at=EXCLUDED.recorded_at""",
            app.settings.mode,
            app.settings.pipeline_version,
            app.workers_available(),
            checks,
            sorted(STUDENT_FAILURES),
            started_at,
        )  # the pool encodes jsonb itself
    return checks


def normalize_email(email: str) -> str:
    email = email.strip().lower()
    if "@" not in email or email.startswith("@") or " " in email or len(email) > 254:
        raise ValueError("not an email address")
    return email
