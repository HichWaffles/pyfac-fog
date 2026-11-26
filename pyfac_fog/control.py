"""The worker's local control surface: a tiny HTTP server with no dependencies beyond asyncio.

    GET  /          the status page (status.html: this laptop's workers, one pause switch)
    GET  /status    this worker's status as JSON
    POST /pause     no new work; running tasks finish        (header X-Fog: 1)
    POST /resume                                              (header X-Fog: 1)

Only the laptop itself can reach it: docker-compose.yml publishes the port on 127.0.0.1. On top of that, requests
must name localhost as their Host (a web page can't use DNS tricks to reach it), and the POSTs need the X-Fog header,
which a page on another site can't send without a CORS preflight that only localhost origins pass."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from importlib import resources
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("fog.control")
LOCAL = {"localhost", "127.0.0.1", "[::1]", "::1"}
REASONS = {
    200: "OK",
    204: "No Content",
    400: "Bad Request",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
}


def _host(value: str) -> str:
    if not value:
        return ""
    return (urlsplit(value if "//" in value else f"//{value}").hostname or "").lower()


def peers() -> list[int]:
    """The status ports of every worker on this laptop, so the page can show them together."""
    raw = os.environ.get("STATUS_PEERS", "")
    return [int(p) for p in raw.split(",") if p.strip().isdigit()]


def status_page() -> bytes:
    """The React status page (ui/: built into the image as pyfac_fog/status.html; in a checkout, ui/dist after
    `npm run build`). Without either, a plain line that still says how to pause."""
    for path in (
        resources.files("pyfac_fog").joinpath("status.html"),
        Path(__file__).resolve().parent.parent / "ui" / "dist" / "status.html",
    ):
        try:
            return path.read_bytes()
        except OSError:
            continue
    return (
        b"<!doctype html><title>PYFAC fog laptop</title><p>The status page isn't built (ui: npm run build). "
        b"Pause or resume this worker with: fog pause, fog resume.</p>"
    )


async def serve(agent, host: str, port: int) -> asyncio.base_events.Server:
    page = status_page()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = (lines[0].split(" ") + ["", ""])[:3]
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            length = int(headers.get("content-length") or 0)
            if length:
                await reader.readexactly(min(length, 65536))
            status, ctype, body, extra = route(method, urlsplit(target).path, headers)
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            status, ctype, body, extra = 400, "text/plain", b"bad request", {}
        reply = [
            f"HTTP/1.1 {status} {REASONS.get(status, '')}",
            f"Content-Type: {ctype}",
            f"Content-Length: {len(body)}",
            "Cache-Control: no-store",
            "X-Content-Type-Options: nosniff",
            "Connection: close",
            *[f"{k}: {v}" for k, v in extra.items()],
        ]
        try:
            writer.write(("\r\n".join(reply) + "\r\n\r\n").encode("latin-1") + body)
            await writer.drain()
        finally:
            writer.close()

    def route(method: str, path: str, headers: dict) -> tuple[int, str, bytes, dict]:
        if _host(headers.get("host", "")) not in LOCAL:
            return 403, "text/plain", b"local requests only", {}
        origin = headers.get("origin", "")
        cors = {}
        if origin:
            if _host(origin) not in LOCAL:
                return 403, "text/plain", b"local pages only", {}
            cors = {
                "Access-Control-Allow-Origin": origin,
                "Vary": "Origin",
                "Access-Control-Allow-Headers": "X-Fog",
                "Access-Control-Allow-Methods": "GET, POST",
            }
        if method == "OPTIONS":
            return 204, "text/plain", b"", cors
        if path == "/" and method == "GET":
            return (
                200,
                "text/html; charset=utf-8",
                page,
                {
                    "Content-Security-Policy": "default-src 'self'; connect-src http://localhost:* http://127.0.0.1:*; "
                    "style-src 'unsafe-inline'; script-src 'unsafe-inline'; font-src data:; img-src data:"
                },
            )
        if path == "/status" and method == "GET":
            return 200, "application/json", json.dumps({**agent.status(), "peers": peers()}).encode(), cors
        if path in ("/pause", "/resume"):
            if method != "POST":
                return 405, "text/plain", b"POST only", cors
            if headers.get("x-fog") != "1":
                return 403, "text/plain", b"missing X-Fog header", cors
            agent.pause() if path == "/pause" else agent.resume()
            return 200, "application/json", json.dumps({**agent.status(), "peers": peers()}).encode(), cors
        return 404, "text/plain", b"not found", cors

    server = await asyncio.start_server(handle, host, port)
    log.info("status page on port %d (the laptop's http://127.0.0.1:%d)", port, port)
    return server
