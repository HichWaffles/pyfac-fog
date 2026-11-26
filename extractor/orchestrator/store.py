"""Small data-access helpers shared by the engine, scheduler and executors."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import asyncpg

TERMINAL = ("succeeded", "dead", "cancelled")

TYPE_BONUS = {
    "scan": 80,
    "ingest": 70,
    "segment": 60,
    "one_shot": 60,
    "extract": 50,
    "embed.segment": 45,
    "merge": 44,
    "link_prepare": 42,
    "relink_prepare": 42,
    "link_embed": 40,
    "link_skills": 40,
    "finalize_skills": 39,
    "summarize": 30,
    "embed.profile": 20,
    "review": 20,
    "cleanup": 18,
    "place": 25,
    "embed.relink": 20,
    "persist": 15,
    "relink_apply": 15,
    "offer_split": 35,
    "offer_extract": 34,
    "embed.offer": 20,
    "offer_persist": 15,
}


def type_bonus(task_type: str) -> int:
    return TYPE_BONUS.get(task_type, TYPE_BONUS.get(task_type.split(".")[0], 10))


def task_id(
    job_id: str,
    task_type: str,
    segment_id: str | None = None,
    chunk: str | int | None = None,
    schema_version: str = "1",
) -> str:
    key = f"{job_id}:{task_type}:{segment_id or '-'}:{chunk if chunk is not None else '-'}:{schema_version}"
    return hashlib.sha256(key.encode()).hexdigest()[:32]


@dataclass
class NewTask:
    id: str
    type: str
    phase: str
    kind: str
    input: dict | None
    segment_id: str | None = None
    depends_on: list[str] = field(default_factory=list)
    dependency_mode: str = "succeeded"
    requirements: dict = field(default_factory=dict)
    est_work_units: float = 1.0
    force_local: bool = False


async def insert_tasks(conn: asyncpg.Connection, job_id: str, job_priority: int, tasks: list[NewTask]) -> int:
    created = 0
    for t in tasks:
        status = "pending" if t.depends_on else "ready"
        result = await conn.execute(
            """INSERT INTO tasks(id, job_id, phase, type, segment_id, kind, status, priority, requirements,
                   depends_on, dependency_mode, est_work_units, force_local)
               VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13) ON CONFLICT (id) DO NOTHING""",
            t.id,
            job_id,
            t.phase,
            t.type,
            t.segment_id,
            t.kind,
            status,
            job_priority * 100 + type_bonus(t.type),
            t.requirements,
            t.depends_on,
            t.dependency_mode,
            t.est_work_units,
            t.force_local,
        )
        if result.endswith("1"):
            created += 1
            await conn.execute(
                "INSERT INTO task_payloads(task_id, input) VALUES($1,$2) ON CONFLICT DO NOTHING",
                t.id,
                t.input if t.input is not None else {},
            )
    return created


async def outputs(
    conn: asyncpg.Connection, job_id: str, task_type: str | None = None, prefix: str | None = None
) -> list[asyncpg.Record]:
    return await conn.fetch(
        """SELECT t.id, t.type, t.segment_id, t.status, p.output, p.input FROM tasks t
           JOIN task_payloads p ON p.task_id = t.id
           WHERE t.job_id=$1 AND ($2::text IS NULL OR t.type=$2) AND ($3::text IS NULL OR t.type LIKE $3 || '%')
           ORDER BY t.created_at, t.id""",
        job_id,
        task_type,
        prefix,
    )
