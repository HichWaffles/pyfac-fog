"""Sign-in by username and password for the fog's copies of the admin app and the recruiting site (apps/), instead of
Google (which can't send people back to a classroom address).

An account only proves who someone is: its identity is the email-style name the apps already decide on (the admin
app's list of admins, the recruiters an admin adds on Recruiting), `<username>@fog.local` unless set otherwise.
So who may do what stays where it was; an account alone opens nothing.

    python -m pyfac_fog.accounts add ali [--identity ali@fog.local]   a new account; prints its password once
    python -m pyfac_fog.accounts reset ali                            a new password, printed once
    python -m pyfac_fog.accounts disable ali | enable ali | remove ali | list

(host.ps1 account … runs these in the dashboard container.) Passwords are stored as scrypt hashes (n=2^15, r=8,
p=1, 16-byte salt), never in clear, and only generated ones are handed out (16 random characters). The dashboard
server checks a sign-in (POST /internal/auth/verify, from the apps, with FOG_AUTH_SECRET) and slows guessing down:
after 5 wrong passwords for a username, or 20 from one browser, within 10 minutes, the next tries are refused for 1
minute, then 2, 4, … up to 15. Database: CLASS_DB, schema `fog`."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import os
import re
import secrets
import sys
import threading
import time

USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,39}$")
IDENTITY = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}$")
N, R, P, DKLEN = 2**15, 8, 1, 32
SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS fog;
CREATE TABLE IF NOT EXISTS fog.accounts (
  username             text PRIMARY KEY CHECK (username ~ '^[a-z0-9][a-z0-9._-]{1,39}$'),
  identity             text NOT NULL UNIQUE,      -- what the apps know: the admin list, recruiters
  password_hash        text NOT NULL,             -- scrypt$n$r$p$salt$hash (base64)
  created_at           timestamptz NOT NULL DEFAULT now(),
  password_changed_at  timestamptz NOT NULL DEFAULT now(),
  disabled_at          timestamptz,
  last_signin_at       timestamptz
);"""


# ── passwords ──────────────────────────────────────────────────────────────────────────────────────────────────
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN, maxmem=64 * 1024 * 1024)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${N}${R}${P}${b64(salt)}${b64(digest)}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.split("$")
        if kind != "scrypt":
            return False
        expected = base64.b64decode(digest)
        got = hashlib.scrypt(
            password.encode(),
            salt=base64.b64decode(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
            maxmem=64 * 1024 * 1024,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


# A hash to check unknown usernames against, so a wrong username takes as long as a wrong password (no telling
# which usernames exist from the time an answer takes).
_DUMMY = hash_password(secrets.token_urlsafe(16))


def generate_password() -> str:
    return secrets.token_urlsafe(12)  # 16 characters, 96 bits


def normalize(username: str) -> str:
    return (username or "").strip().lower()


# ── guessing ───────────────────────────────────────────────────────────────────────────────────────────────────
class Throttle:
    """Wrong passwords per username and per browser (the address the app saw, when it saw one: without it, only
    the username counts, so unknown addresses never share one lock), in memory: after `limit` within `window`
    seconds, refused for 60 s, doubling each time up to 900 s. A right password clears its username."""

    def __init__(self, user_limit: int = 5, client_limit: int = 20, window: float = 600.0, now=time.monotonic):
        self.limits = {"user": user_limit, "client": client_limit}
        self.window, self.now = window, now
        self.failures: dict[tuple[str, str], list[float]] = {}
        self.locked: dict[tuple[str, str], tuple[float, int]] = {}  # key → (until, how many locks so far)
        self.lock = threading.Lock()

    @staticmethod
    def _keys(username: str, client: str) -> list[tuple[str, str]]:
        return [("user", username)] + ([("client", client)] if client else [])

    def retry_after(self, username: str, client: str) -> float:
        with self.lock:
            now = self.now()
            waits = [
                until - now
                for key in self._keys(username, client)
                if (until := self.locked.get(key, (0.0, 0))[0]) > now
            ]
            return max(waits, default=0.0)

    def failed(self, username: str, client: str) -> None:
        with self.lock:
            now = self.now()
            for key in self._keys(username, client):
                recent = [t for t in self.failures.get(key, []) if now - t < self.window] + [now]
                self.failures[key] = recent
                if len(recent) >= self.limits[key[0]]:
                    _, times = self.locked.get(key, (0.0, 0))
                    self.locked[key] = (now + min(60 * 2**times, 900), times + 1)
                    self.failures[key] = []

    def succeeded(self, username: str) -> None:
        with self.lock:
            self.failures.pop(("user", username), None)
            self.locked.pop(("user", username), None)


# ── the database ───────────────────────────────────────────────────────────────────────────────────────────────
async def _connect(dsn: str):
    import asyncpg

    conn = await asyncpg.connect(dsn, timeout=5)
    await conn.execute(SCHEMA_SQL)
    return conn


async def verify(dsn: str, username: str, password: str) -> dict | None:
    """The account's identity when the password is right and the account enabled, else None. Takes about as long
    either way."""
    username = normalize(username)
    conn = await _connect(dsn)
    try:
        row = (
            await conn.fetchrow(
                "SELECT identity, password_hash, disabled_at FROM fog.accounts WHERE username = $1", username
            )
            if USERNAME.match(username)
            else None
        )
        ok = check_password(password or "", row["password_hash"] if row else _DUMMY)
        if not (row and ok and row["disabled_at"] is None):
            return None
        await conn.execute("UPDATE fog.accounts SET last_signin_at = now() WHERE username = $1", username)
        return {"username": username, "identity": row["identity"]}
    finally:
        await conn.close()


async def add(dsn: str, username: str, identity: str | None = None, password: str | None = None) -> str:
    username = normalize(username)
    if not USERNAME.match(username):
        raise ValueError("username: 2 to 40 of a-z, 0-9, '.', '_', '-', starting with a letter or digit")
    identity = (identity or f"{username}@fog.local").strip().lower()
    if not IDENTITY.match(identity):
        raise ValueError("identity: an email-style name, like ali@fog.local")
    password = password or generate_password()
    if len(password) < 12 or password.lower() == username:
        raise ValueError("password: at least 12 characters, not the username")
    conn = await _connect(dsn)
    try:
        await conn.execute(
            "INSERT INTO fog.accounts(username, identity, password_hash) VALUES($1, $2, $3)",
            username,
            identity,
            hash_password(password),
        )
    finally:
        await conn.close()
    return password


async def reset(dsn: str, username: str) -> str:
    password = generate_password()
    conn = await _connect(dsn)
    try:
        done = await conn.execute(
            """UPDATE fog.accounts SET password_hash = $2, password_changed_at = now()
            WHERE username = $1""",
            normalize(username),
            hash_password(password),
        )
    finally:
        await conn.close()
    if done.endswith(" 0"):
        raise ValueError(f"no account {normalize(username)}")
    return password


async def set_disabled(dsn: str, username: str, disabled: bool) -> None:
    conn = await _connect(dsn)
    try:
        done = await conn.execute(
            "UPDATE fog.accounts SET disabled_at = CASE WHEN $2 THEN now() END WHERE username = $1",
            normalize(username),
            disabled,
        )
    finally:
        await conn.close()
    if done.endswith(" 0"):
        raise ValueError(f"no account {normalize(username)}")


async def remove(dsn: str, username: str) -> None:
    conn = await _connect(dsn)
    try:
        done = await conn.execute("DELETE FROM fog.accounts WHERE username = $1", normalize(username))
    finally:
        await conn.close()
    if done.endswith(" 0"):
        raise ValueError(f"no account {normalize(username)}")


async def listing(dsn: str) -> list[dict]:
    conn = await _connect(dsn)
    try:
        return [
            dict(r)
            for r in await conn.fetch("""SELECT username, identity, created_at, last_signin_at,
            disabled_at IS NOT NULL AS disabled FROM fog.accounts ORDER BY username""")
        ]
    finally:
        await conn.close()


async def count(dsn: str) -> int:
    conn = await _connect(dsn)
    try:
        return await conn.fetchval("SELECT count(*) FROM fog.accounts")
    finally:
        await conn.close()


# ── command line (host.ps1 account …) ──────────────────────────────────────────────────────────────────────────
def main() -> None:
    ap = argparse.ArgumentParser(
        prog="python -m pyfac_fog.accounts", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("action", choices=["add", "reset", "disable", "enable", "remove", "list", "ensure-owner"])
    ap.add_argument("username", nargs="?")
    ap.add_argument("--identity", help="add: the email-style name the apps know (default <username>@fog.local)")
    args = ap.parse_args()
    dsn = os.environ.get("CLASS_DB", "")
    if not dsn:
        sys.exit("CLASS_DB isn't set (run this through host.ps1 account)")
    if args.action != "list" and not args.username:
        ap.error(f"{args.action} needs a username")
    try:
        if args.action == "add":
            password = asyncio.run(add(dsn, args.username, args.identity))
            identity = (args.identity or f"{normalize(args.username)}@fog.local").lower()
            print(f"Account {normalize(args.username)} ({identity}). Password, shown once: {password}")
        elif args.action == "ensure-owner":
            # The first admin, made at the host's first start (its identity is the admin app's bootstrap email).
            if asyncio.run(count(dsn)) == 0:
                password = asyncio.run(add(dsn, args.username, args.identity))
                print(f"Owner account {normalize(args.username)}. Password, shown once: {password}")
        elif args.action == "reset":
            print(f"New password for {normalize(args.username)}, shown once: {asyncio.run(reset(dsn, args.username))}")
        elif args.action in ("disable", "enable"):
            asyncio.run(set_disabled(dsn, args.username, args.action == "disable"))
            print(f"{normalize(args.username)} {args.action}d")
        elif args.action == "remove":
            asyncio.run(remove(dsn, args.username))
            print(f"{normalize(args.username)} removed")
        else:
            for a in asyncio.run(listing(dsn)):
                last = a["last_signin_at"].strftime("%Y-%m-%d %H:%M") if a["last_signin_at"] else "never"
                print(
                    f"{a['username']:<20} {a['identity']:<32} last sign-in {last}{'  (disabled)' if a['disabled'] else ''}"
                )
    except ValueError as exc:
        sys.exit(str(exc))
    except Exception as exc:  # asyncpg: a username taken, an identity taken, …
        sys.exit(f"{type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
