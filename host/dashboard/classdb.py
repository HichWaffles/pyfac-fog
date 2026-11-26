"""Read-only queries on the class database for the orchestrator view. The API has no call for a job's task graph
(dependencies, every attempt and where it ran), so these read the tables, in read-only transactions."""

from __future__ import annotations

import asyncio
import json
import time
import uuid

import asyncpg

from host.dashboard.settings import CONFIG


def fetch(sql: str, *args) -> list[dict]:
    if not CONFIG["db"]:
        raise ValueError("no CLASS_DB: start the dashboard with host.ps1")

    async def run() -> list[dict]:
        settings = {"search_path": "resume_extractor,public", "default_transaction_read_only": "on"}
        conn = await asyncpg.connect(CONFIG["db"], timeout=5, server_settings=settings)
        try:
            return [dict(r) for r in await conn.fetch(sql, *args)]
        finally:
            await conn.close()

    return asyncio.run(run())


def _json(value):
    """jsonb comes back as text without a codec."""
    return json.loads(value) if isinstance(value, str) else value


def recent_jobs(files: dict[str, str | None], limit: int = 60) -> list[dict]:
    rows = fetch(
        """SELECT j.id, j.source, j.status, j.phase, j.profile, j.error_code, j.error_detail, j.created_at,
            j.started_at, j.completed_at, j.size_bytes, j.system_retries,
            count(t.id) AS tasks, count(t.id) FILTER (WHERE t.status = 'succeeded') AS done,
            count(t.id) FILTER (WHERE t.status IN ('leased', 'running')) AS running,
            count(t.id) FILTER (WHERE t.status = 'dead') AS dead
        FROM jobs j LEFT JOIN tasks t ON t.job_id = j.id
        WHERE j.profile NOT IN ('relink', 'offers')
        GROUP BY j.id ORDER BY j.created_at DESC LIMIT $1""",
        limit,
    )
    for r in rows:
        r["id"] = str(r["id"])
        r["file"] = files.get(r["id"])
    return rows


def job_graph(job_id: str, files: dict[str, str | None]) -> dict:
    jid = uuid.UUID(job_id)
    job = fetch(
        """SELECT id, status, phase, error_code, error_detail, created_at, started_at, completed_at
        FROM jobs WHERE id = $1""",
        jid,
    )
    if not job:
        raise KeyError("no such job")
    tasks = fetch(
        """SELECT id, phase, type, segment_id, kind, status, depends_on, dependency_mode, priority,
            fog_attempts, local_attempts, last_error, created_at, ready_at, first_started_at, finished_at
        FROM tasks WHERE job_id = $1 ORDER BY created_at""",
        jid,
    )
    attempts = fetch(
        """SELECT a.task_id, a.executor, a.node_id, a.purpose, a.outcome, a.assigned_at, a.acked_at,
            a.finished_at, a.duration_ms, a.model, a.error_code, a.input_tokens, a.output_tokens, a.llm_calls
        FROM task_attempts a JOIN tasks t ON t.id = a.task_id WHERE t.job_id = $1 ORDER BY a.assigned_at""",
        jid,
    )
    names = {str(r["id"]): r["display_name"] for r in fetch("SELECT id, display_name FROM nodes")}
    by_task: dict[str, list] = {}
    for a in attempts:
        nid = str(a.pop("node_id")) if a.get("node_id") else None
        a["laptop"] = names.get(nid, nid[:8]) if nid else ("host" if a["executor"] in ("internal", "local") else None)
        by_task.setdefault(a.pop("task_id"), []).append(a)
    for t in tasks:
        t["attempts"] = by_task.get(t["id"], [])
        t["depends_on"] = list(t["depends_on"] or [])
    return {"job": job[0] | {"id": job_id, "file": files.get(job_id)}, "tasks": tasks, "now": time.time()}


def task_payload(task_id: str) -> dict:
    """What one step was given and what it gave back. Kept until the raw-data purge (30 days); steps that run on the
    host build their input from earlier steps' outputs, so theirs is empty."""
    rows = fetch(
        """SELECT t.id, t.type, t.kind, t.status, p.input, p.output, p.task_id IS NOT NULL AS kept
        FROM tasks t LEFT JOIN task_payloads p ON p.task_id = t.id WHERE t.id = $1""",
        task_id,
    )
    if not rows:
        raise KeyError("no such step")
    r = rows[0]
    return {k: r[k] for k in ("id", "type", "kind", "status", "kept")} | {
        "input": _json(r["input"]),
        "output": _json(r["output"]),
    }
