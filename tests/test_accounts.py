"""Sign-in by username and password (pyfac_fog/accounts.py) and its check on the dashboard server (host/server.py
auth_verify). The database part runs with Postgres (marker postgres); the rest without."""

from __future__ import annotations

import importlib.util
import os
import sys
import uuid
from pathlib import Path

import asyncpg
import pytest

from pyfac_fog import accounts

HOST = Path(__file__).resolve().parents[1] / "host"


def test_passwords_are_stored_as_salted_scrypt_and_checked_in_constant_time():
    stored = accounts.hash_password("correct horse battery")
    assert stored.startswith("scrypt$32768$8$1$") and "correct" not in stored
    assert accounts.hash_password("correct horse battery") != stored, "a new salt each time"
    assert accounts.check_password("correct horse battery", stored)
    assert not accounts.check_password("correct horse batterY", stored)
    assert not accounts.check_password("anything", "not-a-hash")
    assert not accounts.check_password("anything", "bcrypt$1$2$3$4$5")


def test_generated_passwords_are_long_and_random():
    a, b = accounts.generate_password(), accounts.generate_password()
    assert len(a) >= 16 and a != b


def test_usernames():
    assert accounts.USERNAME.match("ali") and accounts.USERNAME.match("ali.ben-salah_2")
    for bad in ("a", "Ali", "-ali", "ali ali", "ali@x", "x" * 41):
        assert not accounts.USERNAME.match(bad), bad
    assert accounts.normalize("  Ali ") == "ali"


def test_throttle_locks_a_username_then_doubles():
    clock = [0.0]
    t = accounts.Throttle(user_limit=5, client_limit=20, now=lambda: clock[0])
    for _ in range(4):
        t.failed("ali", "")
    assert t.retry_after("ali", "") == 0, "four wrong passwords: still allowed"
    t.failed("ali", "")
    assert t.retry_after("ali", "") == 60
    assert t.retry_after("sara", "") == 0, "other usernames unaffected"
    clock[0] = 61
    for _ in range(5):
        t.failed("ali", "")
    assert t.retry_after("ali", "") == 120, "the second lock is twice as long"
    t.succeeded("ali")
    assert t.retry_after("ali", "") == 0


def test_throttle_by_browser_only_when_its_address_is_known():
    t = accounts.Throttle(user_limit=100, client_limit=3, now=lambda: 0.0)
    for name in ("a1", "a2", "a3"):
        t.failed(name, "10.0.0.7")
    assert t.retry_after("a4", "10.0.0.7") == 60, "one browser guessing many usernames"
    assert t.retry_after("a4", "10.0.0.8") == 0
    u = accounts.Throttle(user_limit=100, client_limit=3, now=lambda: 0.0)
    for name in ("a1", "a2", "a3", "a4"):
        u.failed(name, "")
    assert u.retry_after("a5", "") == 0, "unknown addresses never share one lock"


@pytest.fixture
def server(monkeypatch):
    spec = importlib.util.spec_from_file_location("fog_host_server_auth", HOST / "server.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["fog_host_server_auth"] = mod
    spec.loader.exec_module(mod)
    mod.CONFIG.update(auth_secret="s3cret", db="postgresql://unused")
    mod._throttle = accounts.Throttle(user_limit=2, client_limit=10)
    known = {"ali": ("right password!", "ali@fog.local")}

    async def verify(dsn, username, password):
        entry = known.get(username)
        return {"username": username, "identity": entry[1]} if entry and entry[0] == password else None

    monkeypatch.setattr(accounts, "verify", verify)
    return mod


def test_the_check_needs_the_apps_secret(server):
    assert server.auth_verify({"username": "ali", "password": "right password!"}, "")[0] == 403
    assert server.auth_verify({"username": "ali", "password": "right password!"}, "wrong")[0] == 403
    server.CONFIG["auth_secret"] = ""
    assert server.auth_verify({"username": "ali", "password": "right password!"}, "")[0] == 403, "no secret set: off"


def test_the_check_answers_the_identity_or_slows_guessing(server):
    assert server.auth_verify({"username": "Ali", "password": "right password!"}, "s3cret") == (
        200,
        {"username": "ali", "identity": "ali@fog.local"},
    )
    assert server.auth_verify({"username": "ali", "password": "nope"}, "s3cret")[0] == 401
    assert server.auth_verify({"username": "ali", "password": "nope"}, "s3cret")[0] == 401
    status, body = server.auth_verify({"username": "ali", "password": "right password!"}, "s3cret")
    assert status == 429 and body["retry_after_s"] > 0, "locked: even the right password waits"


@pytest.mark.postgres
async def test_accounts_in_the_database():
    pg = os.environ.get("HARNESS_PG", "postgresql://resume:resume@127.0.0.1:55432")
    db = f"fog_accounts_{uuid.uuid4().hex[:8]}"
    admin = await asyncpg.connect(f"{pg}/postgres")
    await admin.execute(f"CREATE DATABASE {db}")
    dsn = f"{pg}/{db}"
    try:
        password = await accounts.add(dsn, "Ali")
        assert await accounts.verify(dsn, "ali", password) == {"username": "ali", "identity": "ali@fog.local"}
        assert await accounts.verify(dsn, "ali", password + "x") is None
        assert await accounts.verify(dsn, "nobody", password) is None
        with pytest.raises(asyncpg.UniqueViolationError):
            await accounts.add(dsn, "ali")  # taken
        with pytest.raises(ValueError):
            await accounts.add(dsn, "sara", password="short")
        new = await accounts.reset(dsn, "ali")
        assert await accounts.verify(dsn, "ali", password) is None and await accounts.verify(dsn, "ali", new)
        await accounts.set_disabled(dsn, "ali", True)
        assert await accounts.verify(dsn, "ali", new) is None
        await accounts.set_disabled(dsn, "ali", False)
        (row,) = await accounts.listing(dsn)
        assert row["last_signin_at"] is not None and not row["disabled"], "a right password records the sign-in"
        await accounts.remove(dsn, "ali")
        assert await accounts.count(dsn) == 0
    finally:
        await admin.execute(f"DROP DATABASE {db} WITH (FORCE)")
        await admin.close()
