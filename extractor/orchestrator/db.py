"""Postgres access (asyncpg) and the migrator: plain SQL files applied in order, recorded in a table."""
from __future__ import annotations

import json
from pathlib import Path

import asyncpg
from pgvector.asyncpg import register_vector

MIGRATIONS = Path(__file__).parent / "migrations"
SCHEMA = "resume_extractor"


async def _init_connection(conn: asyncpg.Connection) -> None:
    await register_vector(conn)
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def create_pool(dsn: str, *, min_size: int = 2, max_size: int = 10) -> asyncpg.Pool:
    # The vector extension and schema must exist before connections register codecs.
    conn = await asyncpg.connect(dsn)
    try:
        await migrate(conn)
    finally:
        await conn.close()
    # search_path as a server setting: a pool's RESET ALL on release would undo a SET.
    return await asyncpg.create_pool(dsn, min_size=min_size, max_size=max_size, init=_init_connection,
                                     server_settings={"search_path": f"{SCHEMA},public"})


async def migrate(conn: asyncpg.Connection) -> list[str]:
    # Only when missing: on Azure only the server's admins may run CREATE EXTENSION vector, even with IF NOT EXISTS
    # and the extension already there, and the orchestrator logs in as pyfac_orchestrator (orchestrator/admin.py).
    if not await conn.fetchval("SELECT 1 FROM pg_extension WHERE extname = 'vector'"):
        await conn.execute("CREATE EXTENSION vector")
    await conn.execute("CREATE SCHEMA IF NOT EXISTS resume_extractor;"
                       "CREATE TABLE IF NOT EXISTS resume_extractor.schema_migrations "
                       "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
    applied = {r["name"] for r in await conn.fetch("SELECT name FROM resume_extractor.schema_migrations")}
    done = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name in applied:
            continue
        async with conn.transaction():
            await conn.execute(path.read_text(encoding="utf-8"))
            await conn.execute("INSERT INTO resume_extractor.schema_migrations(name) VALUES($1)", path.name)
        done.append(path.name)
    return done
