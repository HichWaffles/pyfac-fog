"""The routes. Three audiences:

- the class network (the join desk): /join, /kit.zip, /api/fleet, POST /api/join;
- this laptop (the class page, the orchestrator view): everything under /api, and /, /admin;
- the apps (admin, recruiting), on the dashboard's port only: POST /internal/auth/verify.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from host.dashboard import classdb, joining, orchestrator
from host.dashboard.settings import CONFIG, MAX_UPLOAD, NAME

LOCAL = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
POLLED = ("/api/state", "/api/admin/state", "/api/admin/jobs/", "/api/admin/traffic")  # not logged
CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
    "font-src data:; img-src 'self' data:; frame-ancestors 'none'"
)
HTML = "text/html; charset=utf-8"
TEXT = "text/plain; charset=utf-8"


def page(name: str) -> str:
    """A built page: ui/dist/<name>.html, one self-contained file."""
    try:
        return (CONFIG["ui"] / f"{name}.html").read_text(encoding="utf-8")
    except OSError:
        return (
            "<!doctype html><title>PYFAC fog</title>"
            "<body style='background:#02040a;color:#eff6ff;font-family:sans-serif'>"
            f"<p>The pages aren't built: {CONFIG['ui']} has no {name}.html (cd ui; npm run build).</p>"
        )


def guarded(action: Callable) -> Callable:
    """A bad request or an orchestrator that refuses: a 400 with the reason, not a dropped connection."""

    def run(handler: Handler, url, *args):
        try:
            return action(handler, url, *args)
        except (ValueError, KeyError, httpx.HTTPError) as exc:
            return handler.send(400, {"error": str(exc)[:300]})

    return run


class Handler(BaseHTTPRequestHandler):
    server_version = "pyfac-class"
    trust_all = False  # the dashboard's own port in Docker, published on 127.0.0.1 only
    join_only = False  # the class network's port in Docker

    # Plumbing

    def handle(self):
        try:
            super().handle()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass  # a browser that reloaded mid-answer

    def log_message(self, fmt, *args):
        if not self.path.startswith(POLLED):
            super().log_message(fmt, *args)

    @property
    def local(self) -> bool:
        return not self.join_only and (self.trust_all or self.client_address[0] in LOCAL)

    def same_site(self) -> bool:
        """A page on another site can't make this laptop's browser send CVs or make tokens."""
        origin = self.headers.get("Origin")
        return origin is None or urlparse(origin).hostname in ("127.0.0.1", "localhost")

    def send(self, status: int, body: bytes | str | dict, ctype: str = "application/json", **headers: str) -> None:
        if isinstance(body, dict):
            body = json.dumps(body, default=str)
            ctype = "application/json; charset=utf-8"
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self, limit: int) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ValueError("too big")
        return json.loads(self.rfile.read(length) or b"{}")

    def read_bytes(self, limit: int) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ValueError("too big")
        return self.rfile.read(length)

    def dispatch(self, routes: list[tuple[str, Callable]]) -> None:
        url = urlparse(self.path)
        for pattern, handler in routes:
            m = re.fullmatch(pattern, url.path)
            if m:
                return handler(self, url, *map(unquote, m.groups()))
        return self.send(404, {"error": "not found"})

    def do_GET(self):
        self.dispatch(PUBLIC_GET + (LOCAL_GET if self.local else []))

    def do_POST(self):
        routes = list(PUBLIC_POST)
        if not self.join_only:
            routes += APPS_POST
        if self.local and self.same_site():
            routes += LOCAL_POST
        self.dispatch(routes)

    # The join desk

    def join_page(self, url):
        invites_only = "1" if CONFIG["invites_only"] else ""
        html = page("join").replace("{{HOST}}", CONFIG["host_ip"]).replace("{{INVITES_ONLY}}", invites_only)
        self.send(200, html, HTML)

    def kit(self, url):
        if not CONFIG["kit"].exists():
            return self.send(404, {"error": "no kit built"})
        disposition = 'attachment; filename="pyfac-fog-class.zip"'
        return self.send(200, CONFIG["kit"].read_bytes(), "application/zip", Content_Disposition=disposition)

    def fleet(self, url):
        """Which worker the orchestrator expects: the laptops' updaters follow it (pyfac_fog/updater.py)."""
        answer = orchestrator.fleet_version()
        return self.send(200 if answer else 503, answer or {"error": "the orchestrator doesn't answer"})

    def join(self, url):
        try:
            body = self.read_json(4096)
        except ValueError:
            return self.send(400, {"error": "bad request"})
        status, answer = joining.join_answer(body, self.client_address[0])
        if parse_qs(url.query).get("format") != ["sh"]:
            return self.send(status, answer)
        # join.sh reads KEY=value lines, then the CA, without a JSON parser
        if status != 200:
            return self.send(status, answer["error"], TEXT)
        keys = ("orchestrator", "tls_name", "llm_token", "embed_token")
        return self.send(200, "".join(f"{k.upper()}={answer[k]}\n" for k in keys) + answer["ca_pem"], TEXT)

    # The apps

    def verify_sign_in(self, url):
        try:
            body = self.read_json(4096)
        except ValueError:
            return self.send(400, {"error": "bad request"})
        return self.send(*joining.verify_sign_in(body, self.headers.get("X-Fog-Auth-Secret", "")))

    # This laptop: pages and state

    def dashboard(self, url):
        self.send(200, page("dashboard"), HTML)

    def admin(self, url):
        self.send(200, page("admin"), HTML)

    def class_state(self, url):
        self.send(200, orchestrator.class_state())

    def admin_state(self, url):
        self.send(200, orchestrator.admin_state())

    def job_graph(self, url, job_id):
        try:
            self.send(200, classdb.job_graph(job_id, orchestrator.file_names()))
        except (KeyError, ValueError) as exc:
            self.send(404, {"error": str(exc)})

    def task_payload(self, url, task_id):
        try:
            self.send(200, classdb.task_payload(task_id))
        except (KeyError, ValueError) as exc:
            self.send(404, {"error": str(exc)})

    def proxy(self, url):
        """The orchestrator's request log and its scoring settings, as they are."""
        path = url.path.removeprefix("/api") + (f"?{url.query}" if url.query else "")
        try:
            r = orchestrator.api("GET", path)
            self.send(r.status_code, r.json())
        except (httpx.HTTPError, ValueError) as exc:
            self.send(502, {"error": f"the orchestrator doesn't answer ({type(exc).__name__})"})

    def samples(self, url):
        self.send(200, {"samples": sorted(p.name for p in CONFIG["samples"].glob("*.pdf"))})

    def sample_pdf(self, url, name):
        path = CONFIG["samples"] / Path(name).name
        if not path.is_file():
            return self.send(404, {"error": "no such sample"})
        return self.send(200, path.read_bytes(), "application/pdf")

    # This laptop: actions

    @guarded
    def submit_file(self, url):
        name = Path(self.headers.get("X-Filename") or "cv.pdf").name[:120]
        self.send(202, orchestrator.submit(name, self.read_bytes(MAX_UPLOAD)))

    @guarded
    def submit_sample(self, url):
        path = CONFIG["samples"] / Path(self.read_json(1024)["name"]).name
        if path.suffix != ".pdf" or not path.exists():
            return self.send(404, {"error": "no such sample"})
        return self.send(202, orchestrator.submit(path.name, path.read_bytes()))

    @guarded
    def forward(self, url, kind, item_id, action):
        """Retry a job, revoke a laptop: the orchestrator's own admin calls."""
        r = orchestrator.api("POST", f"/admin/{kind}/{item_id}/{action}")
        self.send(r.status_code, r.json() if r.content else {})

    @guarded
    def make_invite(self, url):
        name = str(self.read_json(1024).get("name", ""))
        text = joining.invite(name)
        self.send(200, text, TEXT, Content_Disposition=f'attachment; filename="{name}.invite"')

    @guarded
    def make_token(self, url):
        name = str(self.read_json(1024).get("name", ""))
        if not NAME.match(name):
            return self.send(400, {"error": "letters, digits and dashes only"})
        return self.send(200, {"name": name, "token": orchestrator.enroll_token(name)})


UUID = r"([0-9a-f-]{36})"
PUBLIC_GET = [(r"/join", Handler.join_page), (r"/kit\.zip", Handler.kit), (r"/api/fleet", Handler.fleet)]
PUBLIC_POST = [(r"/api/join", Handler.join)]
APPS_POST = [(r"/internal/auth/verify", Handler.verify_sign_in)]
LOCAL_GET = [
    (r"/", Handler.dashboard),
    (r"/admin", Handler.admin),
    (r"/api/state", Handler.class_state),
    (r"/api/admin/state", Handler.admin_state),
    (rf"/api/admin/jobs/{UUID}/graph", Handler.job_graph),
    (r"/api/admin/tasks/([^/]{1,300})/payload", Handler.task_payload),
    (r"/api/admin/(?:traffic|scoring)", Handler.proxy),
    (r"/api/samples", Handler.samples),
    (r"/api/samples/([A-Za-z0-9._-]{1,120}\.pdf)", Handler.sample_pdf),
]
LOCAL_POST = [
    (r"/api/submit", Handler.submit_file),
    (r"/api/sample", Handler.submit_sample),
    (rf"/api/admin/(jobs)/{UUID}/(retry)", Handler.forward),
    (rf"/api/admin/(nodes)/{UUID}/(revoke)", Handler.forward),
    (r"/api/invite", Handler.make_invite),
    (r"/api/token", Handler.make_token),
]


def main() -> None:
    if not CONFIG["code"]:
        CONFIG["code"] = f"{secrets.randbelow(10000):04d}"
    if CONFIG["public_port"]:
        desk_handler = type("JoinDesk", (Handler,), {"join_only": True})
        desk = ThreadingHTTPServer(("0.0.0.0", CONFIG["public_port"]), desk_handler)
        threading.Thread(target=desk.serve_forever, daemon=True).start()
        server = ThreadingHTTPServer(("0.0.0.0", CONFIG["port"]), type("Dashboard", (Handler,), {"trust_all": True}))
        desk_port = CONFIG["public_port"]
    else:
        server = ThreadingHTTPServer(("0.0.0.0", CONFIG["port"]), Handler)
        desk_port = CONFIG["port"]
    joins = "invites only" if CONFIG["invites_only"] else f"code {CONFIG['code']}"
    print(f"dashboard on port {CONFIG['port']}, join desk http://{CONFIG['host_ip']}:{desk_port}, {joins}", flush=True)
    server.serve_forever()
