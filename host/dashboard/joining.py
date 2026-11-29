"""Getting into the fog: joining with the class code, invites handed over in person, and the sign-in check the admin
app and the recruiting site call."""

from __future__ import annotations

import asyncio
import hmac
import threading
import time

import httpx

from host.dashboard import orchestrator
from host.dashboard.settings import CONFIG, NAME
from pyfac_fog import accounts

_lock = threading.Lock()
_wrong_codes: dict[str, list[float]] = {}  # per client address, for the rate limit
_throttle = accounts.Throttle()  # wrong passwords

CODE_ATTEMPTS_PER_MINUTE = 8
INVITE_DAYS = 14


def join_answer(body: dict, client: str) -> tuple[int, dict]:
    """What a laptop needs to join with the class code: the orchestrator's address, the CA to check it against, and
    one enrollment token per worker it asks for."""
    if CONFIG["invites_only"]:
        return 403, {"error": "this class joins by invite only: ask the host for yours"}
    now = time.time()
    with _lock:
        recent = [t for t in _wrong_codes.get(client, []) if now - t < 60]
        _wrong_codes[client] = recent
        if len(recent) >= CODE_ATTEMPTS_PER_MINUTE:
            return 429, {"error": "too many wrong codes; wait a minute"}
    if not CONFIG["code"] or not hmac.compare_digest(str(body.get("code", "")), CONFIG["code"]):
        with _lock:
            _wrong_codes.setdefault(client, []).append(now)
        return 403, {"error": "wrong class code (it's on the host's screen)"}
    name = str(body.get("name", ""))
    if not NAME.match(name):
        return 400, {"error": "the name: letters, digits and dashes only"}
    if not CONFIG["ca"].exists():
        return 503, {"error": "the orchestrator isn't started yet"}
    answer = {
        "orchestrator": CONFIG["host_ip"],
        "tls_name": CONFIG["tls_name"],
        "ca_pem": CONFIG["ca"].read_text(encoding="utf-8"),
        "llm_token": "",
        "embed_token": "",
    }
    try:
        if body.get("llm"):
            answer["llm_token"] = orchestrator.enroll_token(f"{name}-llm")
        if body.get("embed"):
            answer["embed_token"] = orchestrator.enroll_token(f"{name}-embed")
    except httpx.HTTPError as exc:
        return 502, {"error": f"the orchestrator didn't make a token ({type(exc).__name__})"}
    return 200, answer


def invite(name: str) -> str:
    """One person's invite file: one-time tokens for 14 days (the orchestrator keeps only their hashes) and the CA
    their laptop checks the orchestrator against. Read by join.ps1 -Invite and join.sh --invite."""
    if not NAME.match(name):
        raise ValueError("the name: letters, digits and dashes only")
    if not CONFIG["ca"].exists():
        raise ValueError("the orchestrator isn't started yet")
    lines = [
        f"# PYFAC fog invite for {name}, made {time.strftime('%Y-%m-%d %H:%M')}. Works once, for {INVITE_DAYS} days.",
        "# Keep it to yourself: whoever has it can join as you. Join with:  .\\join.ps1 -Invite <this file>"
        "   (macOS, Linux: ./join.sh --invite <this file>)",
        f"ORCHESTRATOR={CONFIG['host_ip']}",
        f"TLS_NAME={CONFIG['tls_name']}",
        f"NAME={name}",
        f"LLM_TOKEN={orchestrator.enroll_token(f'{name}-llm', INVITE_DAYS * 86400)}",
        f"EMBED_TOKEN={orchestrator.enroll_token(f'{name}-embed', INVITE_DAYS * 86400)}",
    ]
    if (CONFIG["session_port"], CONFIG["enroll_port"]) != ("8443", "8444"):
        lines += [f"ORCHESTRATOR_PORT={CONFIG['session_port']}", f"ORCHESTRATOR_ENROLL_PORT={CONFIG['enroll_port']}"]
    return "\n".join(lines) + "\n" + CONFIG["ca"].read_text(encoding="utf-8")


def verify_sign_in(body: dict, secret: str) -> tuple[int, dict]:
    """A sign-in to the admin app or the recruiting site: the account's identity, or why not. Only the apps know
    FOG_AUTH_SECRET; `client` in the body is the browser's address as the app saw it, for the throttle."""
    if not CONFIG["auth_secret"] or not hmac.compare_digest(secret.encode(), CONFIG["auth_secret"].encode()):
        return 403, {"error": "forbidden"}
    if not CONFIG["db"]:
        return 503, {"error": "no database"}
    username = accounts.normalize(str(body.get("username", "")))[:64]
    client = str(body.get("client", "")).strip()[:64]
    wait = _throttle.retry_after(username, client)
    if wait > 0:
        return 429, {"error": "too many attempts", "retry_after_s": int(wait) + 1}
    found = asyncio.run(accounts.verify(CONFIG["db"], username, str(body.get("password", ""))[:256]))
    if not found:
        _throttle.failed(username, client)
        return 401, {"error": "wrong username or password"}
    _throttle.succeeded(username)
    return 200, found
