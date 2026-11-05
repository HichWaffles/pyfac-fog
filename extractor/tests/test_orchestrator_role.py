"""pyfac_orchestrator (orchestrator/admin.py ensure_orchestrator_role): the orchestrator's own login instead of the
server's admin. The admin here is like Azure's: CREATEROLE, not a superuser. After the handover the orchestrator, as
pyfac_orchestrator, still migrates, gives the login roles their passwords and passes on the site's grants.

Uses its own database and two roles of its own, dropped at the end. Marked `postgres`."""
from __future__ import annotations

import secrets

import asyncpg
import pytest

from orchestrator.admin import (LOGIN_ROLES, SPONSOR_RECRUIT_GRANTS, STUDENT_RECRUIT_GRANTS, ensure_admin_role,
                                ensure_orchestrator_role, grant_student_search)
from orchestrator.db import create_pool

pytestmark = pytest.mark.postgres
SUPER_DSN = "postgresql://resume:resume@127.0.0.1:55432/postgres"
DB, ADMIN = "resume_extractor_roletest", "re_test_server_admin"
ADMIN_PW, ORCH_PW = secrets.token_hex(16), secrets.token_hex(16)
DSN = f"postgresql://{{}}:{{}}@127.0.0.1:55432/{DB}"


async def _drop(conn: asyncpg.Connection) -> None:
    await conn.execute(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
    for role in ("pyfac_orchestrator", ADMIN):
        await conn.execute(f"DROP ROLE IF EXISTS {role}")


async def test_the_orchestrator_runs_as_its_own_role_not_the_admin():
    root = await asyncpg.connect(SUPER_DSN)
    await _drop(root)
    try:
        await root.execute(f"CREATE ROLE {ADMIN} LOGIN CREATEROLE PASSWORD '{ADMIN_PW}'")
        await root.execute(f"CREATE DATABASE {DB} OWNER {ADMIN}")
        for role in LOGIN_ROLES:                     # made by the admin on Azure, so it holds ADMIN OPTION on them
            if not await root.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role):
                await root.execute(f"CREATE ROLE {role} NOLOGIN")
            await root.execute(f"GRANT {role} TO {ADMIN} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE")
        db = await asyncpg.connect(SUPER_DSN.replace("/postgres", f"/{DB}"))
        await db.execute("CREATE EXTENSION IF NOT EXISTS vector")      # an allow-listed extension on Azure
        # As on Azure: only the server's admins may run CREATE EXTENSION, even IF NOT EXISTS on one already there.
        await db.execute(f"""CREATE FUNCTION no_extensions() RETURNS event_trigger LANGUAGE plpgsql AS $$ BEGIN
                               IF current_user NOT IN ('resume', '{ADMIN}') THEN
                                 RAISE insufficient_privilege USING MESSAGE = 'only azure_pg_admin may CREATE EXTENSION';
                               END IF; END $$;
                             CREATE EVENT TRIGGER no_extensions ON ddl_command_start WHEN TAG IN ('CREATE EXTENSION')
                               EXECUTE FUNCTION no_extensions()""")
        await db.close()

        admin_pool = await create_pool(DSN.format(ADMIN, ADMIN_PW), min_size=1, max_size=2)   # runs the migrations
        await admin_pool.execute("""CREATE SCHEMA pyfac;
            CREATE TABLE pyfac.users(id text PRIMARY KEY, email text, name text);
            CREATE TABLE pyfac.attendee_profiles(user_id text PRIMARY KEY, first_name text, last_name text,
                academic_status text, establishment text, establishment_other text, github_url text, linkedin_url text);
            CREATE TABLE pyfac.sponsors(id int PRIMARY KEY, edition int, published bool, is_current bool,
                logo_url text, website text)""")
        assert await ensure_orchestrator_role(admin_pool, ORCH_PW)
        assert await ensure_orchestrator_role(admin_pool, ORCH_PW)        # again: idempotent
        left = await admin_pool.fetch(f"""
            SELECT relname FROM pg_class WHERE relnamespace = 'resume_extractor'::regnamespace
               AND relkind IN ('r', 'p', 'v', 'm', 'S') AND pg_get_userbyid(relowner) = '{ADMIN}'
            UNION ALL SELECT proname FROM pg_proc WHERE pronamespace = 'resume_extractor'::regnamespace
               AND pg_get_userbyid(proowner) = '{ADMIN}'""")
        assert left == []
        await admin_pool.close()

        pool = await create_pool(DSN.format("pyfac_orchestrator", ORCH_PW), min_size=1, max_size=2)
        try:
            assert await pool.fetchval("SELECT current_user") == "pyfac_orchestrator"
            assert not await pool.fetchval("SELECT rolsuper OR rolcreatedb FROM pg_roles WHERE rolname = current_user")
            assert not await pool.fetchval(f"SELECT pg_has_role(current_user, '{ADMIN}', 'USAGE')")
            assert not await ensure_orchestrator_role(pool, ORCH_PW)      # nothing to hand over to itself
            for role in LOGIN_ROLES:
                await ensure_admin_role(pool, secrets.token_hex(16), role)
            assert await grant_student_search(pool)
            assert await grant_student_search(pool, STUDENT_RECRUIT_GRANTS)
            assert await grant_student_search(pool, SPONSOR_RECRUIT_GRANTS, ("pyfac.sponsors",))
            await pool.execute("INSERT INTO admin_users(email, added_by) VALUES('a@example.com', 'test')")
            await pool.execute("CREATE TABLE later_migration(id int)")   # owns what a future migration makes
            # The site's data stays the site's: only the grants it was given, nothing more.
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await pool.execute("INSERT INTO pyfac.users(id) VALUES('x')")
        finally:
            await pool.close()
    finally:
        await _drop(root)
        await root.close()
