"""The laptop worker with a local control surface: resume_extractor's node agent plus what the laptop's owner sees.

    python -m pyfac_fog.agent        (same flags and environment as `python -m node.agent`, plus STATUS_PORT)

It runs the unchanged agent from resume_extractor (enrollment, mutual TLS, signed Assigns and Results) and adds:
- a status of its own (connected or not, what it's working on, totals, battery, recent tasks), served as JSON and as a
  small page on STATUS_PORT (published only on the laptop's 127.0.0.1, see docker-compose.yml);
- pause / resume from the laptop: no new work while paused, running tasks finish; kept across restarts in /data.
The orchestrator sees a pause through the heartbeat (free_slots 0, paused), so nothing changes on its side."""
from __future__ import annotations

import asyncio
import collections
import logging
import os
import signal
import time
from pathlib import Path

from node.agent import AGENT_VERSION, Agent, NodeRefused, parser

from pyfac_fog import FOG_VERSION
from pyfac_fog.control import serve

log = logging.getLogger("fog")


class FogAgent(Agent):
    """The node agent with a state the laptop can read, and a pause the laptop can set."""

    def __init__(self, args, **kw):
        super().__init__(args, **kw)
        self.role = os.environ.get("FOG_ROLE") or ("llm" if self.runs_llm() else "embed")
        self.state = "starting"
        self.state_since = time.time()
        self.last_error = ""
        self.last_heartbeat_at: float | None = None
        self.connected_since: float | None = None
        self.started: dict[str, tuple[str, float]] = {}            # attempt id → (task type, start time)
        self.recent: collections.deque = collections.deque(maxlen=20)
        self._pause_file = self.dir / "paused"
        self.paused_by_laptop = self._pause_file.exists()
        self.paused = self.paused_by_laptop

    # ── state ────────────────────────────────────────────────────────────────────────────────────────────
    def _set(self, state: str, error: str = "") -> None:
        if state != self.state:
            self.state, self.state_since = state, time.time()
        self.last_error = error

    async def ensure_models(self) -> None:
        self._set("pulling_models")
        await super().ensure_models()

    async def enroll(self) -> None:
        if not (self.dir / "node.crt").exists():
            self._set("enrolling")
        await super().enroll()

    async def session(self) -> None:
        self._set("connecting" if self.state in ("starting", "pulling_models", "enrolling") else "reconnecting",
                  self.last_error)
        try:
            await super().session()
        except BaseException as exc:
            if not self.stopping.is_set():
                self._set("reconnecting", type(exc).__name__ + (f": {exc}" if str(exc) else ""))
            raise
        finally:
            self.connected_since = None
        if not self.stopping.is_set():
            self._set("reconnecting")

    async def _heartbeats(self, interval: int) -> None:
        # Started by the agent when the orchestrator's Welcome arrives: from here the laptop is connected.
        self.connected_since = time.time()
        self._set("connected")
        try:
            while True:
                self.last_heartbeat_at = time.time()
                self.out.put_nowait(self._heartbeat_message())
                if self.args.health_file:
                    Path(self.args.health_file).touch()
                await asyncio.sleep(interval)
        finally:
            self.connected_since = None

    def request_stop(self) -> None:
        self._set("stopping")
        super().request_stop()

    # ── tasks ────────────────────────────────────────────────────────────────────────────────────────────
    def _accept(self, a, stub) -> None:
        super()._accept(a, stub)
        if a.attempt_id in self.running:
            self.started[a.attempt_id] = (a.type, time.time())

    async def _execute(self, a, inp, stub) -> None:
        done, failed = self.stats["done"], self.stats["failed"]
        outcome = "handed back"
        try:
            await super()._execute(a, inp, stub)
            outcome = ("done" if self.stats["done"] > done else "failed" if self.stats["failed"] > failed
                       else "handed back")
        finally:
            task_type, t0 = self.started.pop(a.attempt_id, (a.type, time.time()))
            self.recent.appendleft({"type": task_type, "outcome": outcome, "seconds": round(time.time() - t0, 1),
                                    "at": time.time()})

    # ── laptop controls ──────────────────────────────────────────────────────────────────────────────────
    def pause(self) -> None:
        self.paused_by_laptop = True
        self.paused = True
        self._pause_file.touch()
        self._tell_orchestrator()
        log.info("paused from the laptop: no new work; %d task(s) still finishing", len(self.running))

    def resume(self) -> None:
        if self.stopping.is_set():
            return
        self.paused_by_laptop = False
        self.paused = False
        self._pause_file.unlink(missing_ok=True)
        self._tell_orchestrator()
        log.info("resumed from the laptop")

    def _tell_orchestrator(self) -> None:
        if self.connected_since is not None:
            self.out.put_nowait(self._heartbeat_message())      # free slots and the paused flag, now

    def status(self) -> dict:
        now = time.time()
        battery = self._battery()
        return {
            "name": self.args.name, "role": self.role, "state": self.state,
            "state_seconds": round(now - self.state_since), "last_error": self.last_error,
            "paused": self.paused,
            "paused_by": None if not self.paused else "laptop" if self.paused_by_laptop
            else "stopping" if self.stopping.is_set() else "orchestrator",
            "orchestrator": f"{self.args.orchestrator}:{self.args.port}",
            "connected_seconds": round(now - self.connected_since) if self.connected_since else None,
            "last_heartbeat_seconds": round(now - self.last_heartbeat_at) if self.last_heartbeat_at else None,
            "running": [{"type": t, "seconds": round(now - t0)} for t, t0 in self.started.values()],
            "max_concurrency": self.args.max_concurrency,
            "done": self.stats["done"], "failed": self.stats["failed"],
            "recent": [{"type": r["type"], "outcome": r["outcome"], "seconds": r["seconds"],
                        "ago_seconds": round(now - r["at"])} for r in self.recent],
            "battery": {"level": round(battery[0]), "charging": battery[1]} if battery else None,
            "min_battery": int(os.environ.get("NODE_MIN_BATTERY", "30")),
            "model": self.args.model if self.runs_llm() else None,
            "embed_model": self.args.embed_model if self.runs_embeddings() else None,
            "cert_expires_in_h": round(self._cert_expires_in_h(), 1) if (self.dir / "node.crt").exists() else None,
            "agent_version": AGENT_VERSION, "fog_version": FOG_VERSION,
        }


def fog_parser():
    p = parser()
    p.add_argument("--status-port", type=int, default=int(os.environ.get("STATUS_PORT", 7801)))
    p.add_argument("--status-host", default=os.environ.get("STATUS_HOST", "0.0.0.0"),
                   help="0.0.0.0 inside the container; docker-compose.yml publishes it on the laptop's 127.0.0.1 only")
    return p


async def _main(args) -> None:
    agent = FogAgent(args)
    server = await serve(agent, args.status_host, args.status_port)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, agent.request_stop)
        except (NotImplementedError, RuntimeError):      # Windows event loops: Ctrl+C still raises KeyboardInterrupt
            pass
    try:
        await agent.run()
    except NodeRefused as exc:
        agent._set("refused", str(exc))
        log.error("%s", exc)
        # Keep the status page up so the laptop's owner can read why, until the container is stopped.
        await agent.stopping.wait()
    finally:
        server.close()


def main() -> None:
    args = fog_parser().parse_args()
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s {args.name} %(levelname)s %(message)s")
    asyncio.run(_main(args))


if __name__ == "__main__":
    main()
