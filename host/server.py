"""The class host's dashboard and join desk, beside a local orchestrator in fog mode (host.ps1 starts both).

    python host/server.py          (environment: see CONFIG below; host.ps1 sets it)

On this laptop only (127.0.0.1): the dashboard. Laptops in the fleet with their reliability and speed, CVs sent and
which laptop did each step, a drop zone to send a CV, the class code and the join command to put on the projector.

On the class network: POST /api/join, which classmates' join.ps1 / join.sh call with the class code. It answers
with what joining needs (the orchestrator's address, its certificate name and CA, one enrollment token per worker),
so a laptop joins with one short command. GET /join explains that command to anyone who opens it in a browser.

The orchestrator's API stays on 127.0.0.1 with its key; this server is the only thing that calls it.

For the fog's admin app and recruiting site (apps/), on the dashboard's port only (never the class network's): POST
/internal/auth/verify, their sign-in by username and password (pyfac_fog/accounts.py), with FOG_AUTH_SECRET."""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import httpx

HERE = Path(__file__).resolve().parent
CONFIG = {
    "api": os.environ.get("API_URL", "http://127.0.0.1:8080"),
    "key": os.environ.get("API_KEY", ""),
    "code": os.environ.get("CLASS_CODE", ""),
    "host_ip": os.environ.get("HOST_IP", "127.0.0.1"),
    "tls_name": os.environ.get("TLS_NAME", "pyfac-class"),
    "ca": Path(os.environ.get("CA_PATH", HERE / "run" / "data" / "pki" / "ca.crt")),
    "jobs": Path(os.environ.get("JOBS_FILE", HERE / "run" / "jobs.json")),
    "samples": Path(os.environ.get("SAMPLES_DIR", HERE / "samples")),
    "port": int(os.environ.get("DASHBOARD_PORT", "7900")),
    # In Docker (host/compose.yml) the class network reaches only PUBLIC_PORT, which answers the join desk alone; the
    # dashboard's port is published on the laptop's 127.0.0.1 only. Inside a container every client looks remote, so
    # that split, not the client's address, is what keeps the dashboard to this laptop. Without PUBLIC_PORT (one port,
    # outside Docker), the dashboard answers 127.0.0.1 only.
    "public_port": int(os.environ.get("PUBLIC_PORT") or 0),
    "ui": Path(os.environ.get("UI_DIR", HERE.parent / "ui" / "dist")),
    "session_port": os.environ.get("SESSION_PORT", "8443"),
    "enroll_port": os.environ.get("ENROLL_PORT", "8444"),
    "kit": Path(
        os.environ.get("KIT", HERE / "run" / "kit" / "pyfac-fog-class.zip")
    ),  # laptop side, no secrets     # the built pages (ui/: npm run build)
    "db": os.environ.get("CLASS_DB", ""),  # read-only queries for the orchestrator's view (/admin)
    "invites_only": bool(os.environ.get("INVITES_ONLY")),  # joining only with an invite (host.ps1 invite), no code
    "auth_secret": os.environ.get("FOG_AUTH_SECRET", ""),  # what the apps send to check a sign-in; empty: no sign-in
}
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,40}$")
LOCAL = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
MAX_UPLOAD = 8 * 1024 * 1024

_lock = threading.Lock()
_failures: dict[str, list[float]] = {}  # wrong class codes per address, for a small rate limit
_throttle = None  # wrong passwords (pyfac_fog.accounts.Throttle), made on first use


def auth_verify(body: dict, secret: str) -> tuple[int, dict]:
    """A sign-in to the admin app or the recruiting site: the account's identity, or why not. Only for the apps
    (FOG_AUTH_SECRET); `client` is the browser's address as the app saw it, for the throttle."""
    global _throttle
    from pyfac_fog import accounts

    if not CONFIG["auth_secret"] or not hmac.compare_digest(secret.encode(), CONFIG["auth_secret"].encode()):
        return 403, {"error": "forbidden"}
    if not CONFIG["db"]:
        return 503, {"error": "no database"}
    with _lock:
        _throttle = _throttle or accounts.Throttle()
    username = accounts.normalize(str(body.get("username", "")))[:64]
    client = str(body.get("client", "")).strip()[:64]  # empty: the app didn't see the browser's address
    wait = _throttle.retry_after(username, client)
    if wait > 0:
        return 429, {"error": "too many attempts", "retry_after_s": int(wait) + 1}
    import asyncio

    found = asyncio.run(accounts.verify(CONFIG["db"], username, str(body.get("password", ""))[:256]))
    if not found:
        _throttle.failed(username, client)
        return 401, {"error": "wrong username or password"}
    _throttle.succeeded(username)
    return 200, found


# One client for every call: a new one each time costs seconds on Windows (TLS setup and the proxy lookup), and the
# API is on this laptop, so no proxy applies anyway.
_client = httpx.Client(timeout=20, trust_env=False, headers={"X-Caller": "dashboard"})  # named in the Requests log


def api(method: str, path: str, **kw) -> httpx.Response:
    headers = {"Authorization": f"Bearer {CONFIG['key']}"} if CONFIG["key"] else {}
    return _client.request(method, CONFIG["api"] + path, headers=headers, **kw)


def load_jobs() -> list[dict]:
    try:
        return json.loads(CONFIG["jobs"].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save_jobs(jobs: list[dict]) -> None:
    CONFIG["jobs"].parent.mkdir(parents=True, exist_ok=True)
    CONFIG["jobs"].write_text(json.dumps(jobs, indent=1), encoding="utf-8")


def enroll_token(display_name: str, ttl_s: int = 3600) -> str:
    r = api(
        "POST",
        "/admin/enrollment-tokens",
        data={"display_name": display_name, "trust_tier": "trusted", "region": "class", "ttl_s": str(ttl_s)},
    )
    r.raise_for_status()
    return r.json()["token"]


def state() -> dict:
    """Everything the dashboard shows, in one call."""
    out: dict = {
        "code": "" if CONFIG["invites_only"] else CONFIG["code"],
        "invites_only": CONFIG["invites_only"],
        "host_ip": CONFIG["host_ip"],
        "port": CONFIG["port"],
        "nodes": [],
        "jobs": [],
        "orchestrator": None,
        "release": os.environ.get("FOG_BUILD") or None,
    }
    try:
        out["orchestrator"] = api("GET", "/readyz").json()
        out["nodes"] = api("GET", "/admin/nodes").json()
    except (httpx.HTTPError, ValueError) as exc:
        out["error"] = f"the orchestrator doesn't answer ({type(exc).__name__})"
        return out
    names = {n["id"][:8]: n.get("name") or n["id"][:8] for n in out["nodes"]}
    jobs = load_jobs()
    for job in jobs[-30:]:
        if job.get("final"):
            out["jobs"].append(job)
            continue
        try:
            s = api("GET", f"/v1/jobs/{job['id']}").json()
        except (httpx.HTTPError, ValueError):
            out["jobs"].append(job)
            continue
        steps = [
            {
                "type": t["type"],
                "status": t["status"],
                "laptop": names.get(t["node"], t["node"]) if t["node"] else ("host" if t["executor"] else None),
                "ms": t["ms"],
            }
            for t in s.get("tasks", [])
        ]
        job.update(
            status=s["status"],
            phase=s.get("phase"),
            error=s.get("error"),
            steps=steps,
            started_at=str(s.get("started_at") or ""),
            completed_at=str(s.get("completed_at") or ""),
        )
        if s["status"] in ("completed", "failed", "cancelled"):
            job["final"] = True
            if s["status"] == "completed":
                job["summary"] = summarize(job["id"])
        out["jobs"].append(job)
    with _lock:
        current = {j["id"]: j for j in load_jobs()}
        for j in out["jobs"]:
            current[j["id"]] = j
        save_jobs(list(current.values()))
    out["jobs"].reverse()
    return out


# ── The orchestrator's view (/admin): read-only queries on the class database, beside its admin API ──────────
# The API has no call for a job's task graph (depends_on, every attempt and where it ran), so this reads the tables.
# The page is local-only like the dashboard; nothing here writes to the database.


def db_fetch(sql: str, *args) -> list[dict]:
    import asyncio

    import asyncpg

    async def run():
        conn = await asyncpg.connect(
            CONFIG["db"],
            timeout=5,
            server_settings={"search_path": "resume_extractor,public", "default_transaction_read_only": "on"},
        )
        try:
            return [dict(r) for r in await conn.fetch(sql, *args)]
        finally:
            await conn.close()

    if not CONFIG["db"]:
        raise ValueError("no CLASS_DB: start the dashboard with host.ps1")
    return asyncio.run(run())


def node_names() -> dict[str, str]:
    return {str(r["id"]): r["display_name"] for r in db_fetch("SELECT id, display_name FROM nodes")}


def admin_jobs(limit: int = 60) -> list[dict]:
    files = {j["id"]: j.get("file") for j in load_jobs()}
    rows = db_fetch(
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


def job_graph(job_id: str) -> dict:
    import uuid

    jid = uuid.UUID(job_id)
    job = db_fetch(
        """SELECT id, status, phase, error_code, error_detail, created_at, started_at, completed_at
        FROM jobs WHERE id = $1""",
        jid,
    )
    if not job:
        raise KeyError("no such job")
    tasks = db_fetch(
        """SELECT id, phase, type, segment_id, kind, status, depends_on, dependency_mode, priority,
            fog_attempts, local_attempts, last_error, created_at, ready_at, first_started_at, finished_at
        FROM tasks WHERE job_id = $1 ORDER BY created_at""",
        jid,
    )
    attempts = db_fetch(
        """SELECT a.task_id, a.executor, a.node_id, a.purpose, a.outcome, a.assigned_at, a.acked_at,
            a.finished_at, a.duration_ms, a.model, a.error_code, a.input_tokens, a.output_tokens, a.llm_calls
        FROM task_attempts a JOIN tasks t ON t.id = a.task_id WHERE t.job_id = $1 ORDER BY a.assigned_at""",
        jid,
    )
    names = node_names()
    by_task: dict[str, list] = {}
    for a in attempts:
        nid = str(a.pop("node_id")) if a.get("node_id") else None
        a["laptop"] = names.get(nid, nid[:8]) if nid else ("host" if a["executor"] in ("internal", "local") else None)
        by_task.setdefault(a.pop("task_id"), []).append(a)
    for t in tasks:
        t["attempts"] = by_task.get(t["id"], [])
        t["depends_on"] = list(t["depends_on"] or [])
    j = job[0] | {"id": job_id, "file": {x["id"]: x.get("file") for x in load_jobs()}.get(job_id)}
    return {"job": j, "tasks": tasks, "now": time.time()}


def task_payload(task_id: str) -> dict:
    """What one step was given and what it gave back (task_payloads), for the job graph's step window. Kept until the
    raw-data retention purge (30 days); internal steps (on the host) build their input from earlier steps' outputs,
    so theirs is empty."""
    rows = db_fetch(
        """SELECT t.id, t.type, t.kind, t.status, p.input, p.output, p.task_id IS NOT NULL AS kept
        FROM tasks t LEFT JOIN task_payloads p ON p.task_id = t.id WHERE t.id = $1""",
        task_id,
    )
    if not rows:
        raise KeyError("no such step")
    r = rows[0]
    parse = lambda v: json.loads(v) if isinstance(v, str) else v  # noqa: E731  (jsonb comes back as text here)
    return {
        "id": r["id"],
        "type": r["type"],
        "kind": r["kind"],
        "status": r["status"],
        "kept": r["kept"],
        "input": parse(r["input"]),
        "output": parse(r["output"]),
    }


def admin_state() -> dict:
    out: dict = {}
    for key, path in (
        ("overview", "/admin/overview"),
        ("nodes", "/admin/nodes"),
        ("decisions", "/admin/decisions?limit=40"),
    ):
        try:
            r = api("GET", path)
            r.raise_for_status()
            out[key] = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            out.setdefault("errors", []).append(f"{path}: {type(exc).__name__}")
    try:
        out["jobs"] = admin_jobs()
    except Exception as exc:  # the database: shown on the page, the rest still works
        out.setdefault("errors", []).append(f"jobs: {type(exc).__name__}: {str(exc)[:200]}")
    names = {n["id"]: n.get("name") for n in out.get("nodes", [])}
    for d in out.get("decisions", []):
        d["chosen_name"] = names.get(d.get("chosen"), (d.get("chosen") or "")[:8])
        for r in d.get("ranked", []):
            r["name"] = names.get(r.get("node"), (r.get("node") or "")[:8])
    out["code"], out["host_ip"] = ("" if CONFIG["invites_only"] else CONFIG["code"]), CONFIG["host_ip"]
    out["invites_only"] = CONFIG["invites_only"]
    return out


def summarize(job_id: str) -> dict | None:
    """A few lines of the profile for the dashboard: what was read, not the whole JSON."""
    try:
        r = api("GET", f"/v1/jobs/{job_id}/result")
        if r.status_code != 200:
            return None
        p = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    skills = [{"name": s.get("name"), "linked": s.get("link_status") == "resolved"} for s in p.get("skills") or []]
    exp = [" · ".join(x for x in (e.get("title"), e.get("company")) if x) for e in p.get("experiences") or []]
    edu = [" · ".join(x for x in (e.get("degree"), e.get("institution")) if x) for e in p.get("education") or []]
    return {
        "skills": [s for s in skills if s["name"]][:40],
        "experience": [e for e in exp if e][:6],
        "education": [e for e in edu if e][:4],
        "summary": ((p.get("summaries") or {}).get("profile") or "")[:500],
    }


def submit(filename: str, data: bytes) -> dict:
    r = api("POST", "/v1/jobs", files={"file": (filename, data)}, data={"profile": "staged", "source": "api"})
    if r.status_code != 202:
        raise ValueError(r.json().get("detail") or r.text)
    job = {"id": r.json()["job_id"], "file": filename, "sent_at": time.time(), "status": "queued"}
    with _lock:
        jobs = load_jobs()
        jobs.append(job)
        save_jobs(jobs)
    return job


def join_answer(body: dict, client: str) -> tuple[int, dict]:
    if CONFIG["invites_only"]:
        return 403, {"error": "this class joins by invite only: ask the host for yours"}
    now = time.time()
    with _lock:
        recent = [t for t in _failures.get(client, []) if now - t < 60]
        _failures[client] = recent
        if len(recent) >= 8:
            return 429, {"error": "too many wrong codes; wait a minute"}
    if not CONFIG["code"] or not hmac.compare_digest(str(body.get("code", "")), CONFIG["code"]):
        with _lock:
            _failures.setdefault(client, []).append(now)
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
            answer["llm_token"] = enroll_token(f"{name}-llm")
        if body.get("embed"):
            answer["embed_token"] = enroll_token(f"{name}-embed")
    except httpx.HTTPError as exc:
        return 502, {"error": f"the orchestrator didn't make a token ({type(exc).__name__})"}
    return 200, answer


def page(name: str) -> str:
    """A built page (ui/dist/<name>.html: React, one self-contained file)."""
    try:
        return (CONFIG["ui"] / f"{name}.html").read_text(encoding="utf-8")
    except OSError:
        return (
            f"<!doctype html><title>PYFAC fog</title><body style='background:#02040a;color:#eff6ff;font-family:sans-serif'>"
            f"<p>The pages aren't built: {CONFIG['ui']} has no {name}.html (cd ui; npm run build, or use the Docker image).</p>"
        )


def invite(name: str) -> str:
    """One person's invite, to hand over yourself: their one-time tokens (24 h; the orchestrator keeps only their
    hashes) and the CA their laptop checks the orchestrator against. join -Invite / join.sh --invite read it; it has the
    join desk's line format, so nothing in it travels over the Wi-Fi in the clear."""
    if not NAME.match(name):
        raise ValueError("the name: letters, digits and dashes only")
    if not CONFIG["ca"].exists():
        raise ValueError("the orchestrator isn't started yet")
    lines = [
        f"# PYFAC fog invite for {name}, made {time.strftime('%Y-%m-%d %H:%M')}. Works once, for 24 hours.",
        "# Keep it to yourself: whoever has it can join as you. Join with:  .\\join.ps1 -Invite <this file>"
        "   (macOS, Linux: ./join.sh --invite <this file>)",
        f"ORCHESTRATOR={CONFIG['host_ip']}",
        f"TLS_NAME={CONFIG['tls_name']}",
        f"NAME={name}",
        f"LLM_TOKEN={enroll_token(f'{name}-llm', 86400)}",
        f"EMBED_TOKEN={enroll_token(f'{name}-embed', 86400)}",
    ]
    if (CONFIG["session_port"], CONFIG["enroll_port"]) != ("8443", "8444"):
        lines += [f"ORCHESTRATOR_PORT={CONFIG['session_port']}", f"ORCHESTRATOR_ENROLL_PORT={CONFIG['enroll_port']}"]
    return "\n".join(lines) + "\n" + CONFIG["ca"].read_text(encoding="utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "pyfac-class"
    trust_all = False  # the dashboard's own port in Docker: published on 127.0.0.1 only
    join_only = False  # the class network's port in Docker: the join desk and nothing else

    def handle(self):
        try:
            super().handle()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass  # a browser that reloaded mid-answer

    def log_message(self, fmt, *args):  # one line per request, without the noise of the 2 s refresh
        if not self.path.startswith(("/api/state", "/api/admin/state", "/api/admin/jobs/", "/api/admin/traffic")):
            super().log_message(fmt, *args)

    @property
    def local(self) -> bool:
        return not self.join_only and (self.trust_all or self.client_address[0] in LOCAL)

    def send(self, status: int, body: bytes | str | dict, ctype: str = "application/json") -> None:
        if isinstance(body, dict):
            body = json.dumps(body, default=str)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype if ctype != "application/json" else "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if ctype.startswith("text/html"):
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                "script-src 'self' 'unsafe-inline'; font-src data:; img-src 'self' data:; "
                "frame-ancestors 'none'",
            )
        self.end_headers()
        self.wfile.write(body)

    def body(self, limit: int) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ValueError("too big")
        return self.rfile.read(length)

    def same_site(self) -> bool:
        """A page on another site can't make this laptop's browser send CVs or make tokens."""
        origin = self.headers.get("Origin")
        return origin is None or urlparse(origin).hostname in ("127.0.0.1", "localhost")

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/join":
            return self.send(
                200,
                page("join")
                .replace("{{HOST}}", CONFIG["host_ip"])
                .replace("{{INVITES_ONLY}}", "1" if CONFIG["invites_only"] else ""),
                "text/html; charset=utf-8",
            )
        if url.path == "/kit.zip" and CONFIG["kit"].exists():  # the classmates' kit: no secret in it (pack.py)
            data = CONFIG["kit"].read_bytes()
            self.send_response(200)
            for k, v in (
                ("Content-Type", "application/zip"),
                ("Content-Length", str(len(data))),
                ("Content-Disposition", 'attachment; filename="pyfac-fog-class.zip"'),
            ):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
            return None
        if not self.local:
            return self.send(404, {"error": "not found"})
        if url.path == "/":
            return self.send(200, page("dashboard"), "text/html; charset=utf-8")
        if url.path == "/api/state":
            return self.send(200, state())
        if url.path == "/admin":
            return self.send(200, page("admin"), "text/html; charset=utf-8")
        if url.path == "/api/admin/state":
            return self.send(200, admin_state())
        m = re.fullmatch(r"/api/admin/jobs/([0-9a-f-]{36})/graph", url.path)
        if m:
            try:
                return self.send(200, job_graph(m.group(1)))
            except (KeyError, ValueError) as exc:
                return self.send(404, {"error": str(exc)})
        if url.path in ("/api/admin/traffic", "/api/admin/scoring"):
            try:  # the orchestrator's request log, and how it picks a laptop
                r = api("GET", url.path.replace("/api", "", 1) + (f"?{url.query}" if url.query else ""))
                return self.send(r.status_code, r.json())
            except (httpx.HTTPError, ValueError) as exc:
                return self.send(502, {"error": f"the orchestrator doesn't answer ({type(exc).__name__})"})
        m = re.fullmatch(r"/api/admin/tasks/([^/]{1,300})/payload", url.path)
        if m:
            try:
                return self.send(200, task_payload(unquote(m.group(1))))
            except (KeyError, ValueError) as exc:
                return self.send(404, {"error": str(exc)})
        if url.path == "/api/samples":
            return self.send(200, {"samples": sorted(p.name for p in CONFIG["samples"].glob("*.pdf"))})
        m = re.fullmatch(r"/api/samples/([A-Za-z0-9._-]{1,120}\.pdf)", url.path)
        if m:  # a sample CV itself, to look at before sending it
            path = CONFIG["samples"] / Path(unquote(m.group(1))).name
            if not path.is_file():
                return self.send(404, {"error": "no such sample"})
            return self.send(200, path.read_bytes(), "application/pdf")
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        url = urlparse(self.path)
        if url.path == "/internal/auth/verify" and not self.join_only:
            try:
                body = json.loads(self.body(4096) or b"{}")
            except ValueError:
                return self.send(400, {"error": "bad request"})
            return self.send(*auth_verify(body, self.headers.get("X-Fog-Auth-Secret", "")))
        if url.path == "/api/join":
            try:
                body = json.loads(self.body(4096) or b"{}")
            except ValueError:
                return self.send(400, {"error": "bad request"})
            status, answer = join_answer(body, self.client_address[0])
            if parse_qs(url.query).get("format") == ["sh"]:  # join.sh reads lines, without a JSON parser
                if status != 200:
                    return self.send(status, answer["error"], "text/plain; charset=utf-8")
                text = "".join(
                    f"{k.upper()}={answer[k]}\n" for k in ("orchestrator", "tls_name", "llm_token", "embed_token")
                )
                return self.send(200, text + answer["ca_pem"], "text/plain; charset=utf-8")
            return self.send(status, answer)
        if not self.local or not self.same_site():
            return self.send(404, {"error": "not found"})
        try:
            if url.path == "/api/submit":
                name = Path(self.headers.get("X-Filename") or "cv.pdf").name[:120]
                return self.send(202, submit(name, self.body(MAX_UPLOAD)))
            if url.path == "/api/sample":
                sample = Path(json.loads(self.body(1024))["name"]).name
                path = CONFIG["samples"] / sample
                if path.suffix != ".pdf" or not path.exists():
                    return self.send(404, {"error": "no such sample"})
                return self.send(202, submit(sample, path.read_bytes()))
            m = re.fullmatch(r"/api/admin/jobs/([0-9a-f-]{36})/retry", url.path)
            if m:
                r = api("POST", f"/admin/jobs/{m.group(1)}/retry")
                return self.send(r.status_code, r.json() if r.content else {})
            m = re.fullmatch(r"/api/admin/nodes/([0-9a-f-]{36})/revoke", url.path)
            if m:
                r = api("POST", f"/admin/nodes/{m.group(1)}/revoke")
                return self.send(r.status_code, r.json() if r.content else {})
            if url.path == "/api/invite":
                name = str(json.loads(self.body(1024) or b"{}").get("name", ""))
                text = invite(name)
                self.send_response(200)
                for k, v in (
                    ("Content-Type", "text/plain; charset=utf-8"),
                    ("Cache-Control", "no-store"),
                    ("Content-Disposition", f'attachment; filename="{name}.invite"'),
                    ("Content-Length", str(len(text.encode()))),
                ):
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(text.encode())
                return None
            if url.path == "/api/token":
                name = json.loads(self.body(1024)).get("name", "")
                if not NAME.match(name):
                    return self.send(400, {"error": "letters, digits and dashes only"})
                return self.send(200, {"name": name, "token": enroll_token(name)})
        except (ValueError, KeyError, httpx.HTTPError) as exc:
            return self.send(400, {"error": str(exc)[:300]})
        return self.send(404, {"error": "not found"})


def main() -> None:
    if not CONFIG["code"]:
        CONFIG["code"] = f"{secrets.randbelow(10000):04d}"
    if CONFIG["public_port"]:
        public = ThreadingHTTPServer(
            ("0.0.0.0", CONFIG["public_port"]), type("JoinDesk", (Handler,), {"join_only": True})
        )
        threading.Thread(target=public.serve_forever, daemon=True).start()
        server = ThreadingHTTPServer(("0.0.0.0", CONFIG["port"]), type("Dashboard", (Handler,), {"trust_all": True}))
        desk = CONFIG["public_port"]
    else:
        server = ThreadingHTTPServer(("0.0.0.0", CONFIG["port"]), Handler)
        desk = CONFIG["port"]
    print(
        f"dashboard on port {CONFIG['port']}  join desk http://{CONFIG['host_ip']}:{desk}  "
        f"{'invites only' if CONFIG['invites_only'] else 'code ' + CONFIG['code']}",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
