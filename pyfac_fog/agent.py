"""The laptop worker with a local control surface: resume_extractor's node agent plus what the laptop's owner sees.

    python -m pyfac_fog.agent        (same flags and environment as `python -m node.agent`, plus STATUS_PORT)

It runs the unchanged agent from resume_extractor (enrollment, mutual TLS, signed Assigns and Results) and adds:
- a status of its own (connected or not, what it's working on, totals, battery, recent tasks), served as JSON and as a
  small page on STATUS_PORT (published only on the laptop's 127.0.0.1, see docker-compose.yml);
- pause / resume from the laptop: no new work while paused, running tasks finish; kept across restarts in /data.
  The orchestrator sees a pause through the heartbeat (free_slots 0, paused), so nothing changes on its side;
- what the orchestrator scores it by: the laptop's hardware (from join.ps1 / join.sh, which see the real machine
  rather than Docker's VM) and the exact build of each model it holds (quantisation and digest, from Ollama), in its
  capabilities; and how busy the laptop is with other things, in each heartbeat;
- a way back for a laptop that stayed offline more than a day (its 24-hour certificate expired, so it can't renew):
  it enrolls again with the token of a new invite, or stops in the state "expired" saying what to do."""

from __future__ import annotations

import asyncio
import collections
import logging
import os
import signal
import time
from pathlib import Path

import grpc
import httpx

from node.agent import AGENT_VERSION, Agent, NodeRefused, parser
from pyfac_fog import FOG_VERSION
from pyfac_fog.control import serve

log = logging.getLogger("fog")

# A laptop's certificate lasts 24 hours and renews only over a live session, so one that stayed offline longer can't
# connect again. Its identity (in the worker's Docker volume) is replaced with a fresh enrollment when an invite's
# token is at hand; otherwise the worker stops with this message.
EXPIRED_MESSAGE = (
    "This laptop's certificate expired (offline more than a day): ask the host for a new invite, "
    "then run fog leave and join again."
)
EXPIRY_MARGIN_S = 300  # a certificate this close to its end is treated as expired
IDENTITY_FILES = ("node.crt", "node.key", "keys.json", "ca.crt")


def present(d: dict) -> dict:
    """The entries that have a value."""
    return {k: v for k, v in d.items() if v}


class IdentityExpired(NodeRefused):
    """This worker's certificate expired and no token could enroll it again."""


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
        self.started: dict[str, tuple[str, float]] = {}  # attempt id → (task type, start time)
        self.recent: collections.deque = collections.deque(maxlen=20)
        self._pause_file = self.dir / "paused"
        self.paused_by_laptop = self._pause_file.exists()
        self.paused = self.paused_by_laptop
        self.builds: dict[str, dict] = {}  # model name → quantization, digest, parameters
        self._util = (0.0, 0.0)  # cpu, ram: the laptop's load besides our tasks
        self._sampler: asyncio.Task | None = None

    # state
    def _set(self, state: str, error: str = "") -> None:
        if state != self.state:
            self.state, self.state_since = state, time.time()
        self.last_error = error

    async def ensure_models(self) -> None:
        self._set("pulling_models")
        await super().ensure_models()
        await self._read_builds()

    async def _read_builds(self) -> None:
        """Which build of each model Ollama holds: a floating tag like qwen3:4b moves to another build when Ollama
        republishes it, and the orchestrator compares laptops (and accepts embeddings) per build."""
        wanted = [self.args.model] if self.runs_llm() else []
        if self.runs_embeddings():
            wanted.append(self.args.embed_model)
        try:
            async with httpx.AsyncClient(base_url=self.args.ollama_url.rstrip("/"), timeout=10) as http:
                tags = {m["name"]: m for m in (await http.get("/api/tags")).json().get("models", [])}
                for name in wanted:
                    tag = tags.get(name) or tags.get(f"{name}:latest") or {}
                    details = tag.get("details")
                    if not details:
                        details = (await http.post("/api/show", json={"model": name})).json().get("details", {})
                    self.builds[name] = present(
                        {
                            "quantization": (details.get("quantization_level") or "").upper(),
                            "parameters": details.get("parameter_size"),
                            "digest": tag.get("digest"),
                        }
                    )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning(
                "couldn't read the models' builds from Ollama (%s): the orchestrator may send no embedding work", exc
            )

    @staticmethod
    def hardware() -> dict:
        """The laptop as join.ps1 / join.sh saw it (FOG_*), else what this container sees (Docker's VM on Windows and
        macOS: fewer cores and less memory than the laptop). Self-reported: the orchestrator only starts from it."""
        env = os.environ.get
        try:
            import psutil

            ram = psutil.virtual_memory().total // 2**20
        except Exception:
            ram = None
        gpu = present(
            {
                "vendor": env("FOG_GPU_VENDOR"),
                "name": env("FOG_GPU_NAME"),
                "vram_mb": int(env("FOG_GPU_MB") or 0) or None,
            }
        )
        return present(
            {
                "gpu": gpu,
                "cpu_cores": int(env("FOG_CPU_CORES") or 0) or os.cpu_count(),
                "ram_mb": int(env("FOG_RAM_MB") or 0) or ram,
                "os": env("FOG_OS"),
            }
        )

    def capabilities(self) -> dict:
        # worker_version: a fingerprint of this worker's code (set by CI): the orchestrator gives work only to
        # laptops running the worker it expects; the updater keeps this one on it. release: the commit, for display.
        caps = super().capabilities() | {
            "hardware": self.hardware(),
            "release": os.environ.get("FOG_BUILD", ""),
            "worker_version": os.environ.get("WORKER_VERSION", ""),
        }
        if "llm" in caps:
            caps["llm"] = caps["llm"] | self.builds.get(self.args.model, {})
        if "embedder" in caps:
            caps["embedder"] = caps["embedder"] | self.builds.get(self.args.embed_model, {})
        return caps

    async def _sample_load(self) -> None:
        """The laptop's CPU and memory use, sampled only while no task of ours runs: the orchestrator already counts
        our own tasks, and wants to know whether the owner is busy (a game, a build) rather than whether we are."""
        import psutil

        psutil.cpu_percent(None)
        while True:
            await asyncio.sleep(5)
            cpu = psutil.cpu_percent(None) / 100
            if not self.running:
                self._util = (cpu, psutil.virtual_memory().percent / 100)

    def _heartbeat_message(self):
        msg = super()._heartbeat_message()
        msg.heartbeat.util.cpu, msg.heartbeat.util.ram = self._util
        return msg

    # identity
    async def enroll(self) -> None:
        await self._replace_expired_identity()
        if not (self.dir / "node.crt").exists():
            self._set("enrolling")
        await super().enroll()

    def _cert_lapsed(self) -> bool:
        return (
            not self.args.insecure_dev
            and (self.dir / "node.crt").exists()
            and self._cert_expires_in_h() * 3600 < EXPIRY_MARGIN_S
        )

    async def _replace_expired_identity(self) -> None:
        """An expired certificate (or one with minutes left) can't open a session, so it can never renew: enroll again
        with ENROLLMENT_TOKEN (from a new invite), keeping the old identity as *.expired. The old identity is put back
        when enrollment fails, so the next start tries again. Without a token, or when the orchestrator refuses it,
        IdentityExpired: the worker stops and says what to do. A certificate with a few minutes left is kept in those
        cases instead: a session may still renew it."""
        if not self._cert_lapsed():
            return
        still_valid = self._cert_expires_in_h() > 0
        if not self.args.enroll_token:
            if still_valid:
                return
            log.error("the certificate expired %.1f h ago and no enrollment token is set", -self._cert_expires_in_h())
            raise IdentityExpired(EXPIRED_MESSAGE)
        log.warning(
            "the certificate %s: enrolling again with the invite's token",
            "expires in minutes" if still_valid else f"expired {-self._cert_expires_in_h():.1f} h ago",
        )
        moved = self._set_identity_aside()
        self._set("enrolling")
        try:
            await Agent.enroll(self)
        except grpc.aio.AioRpcError as exc:
            self._restore_identity(moved)
            if exc.code() not in (grpc.StatusCode.UNAUTHENTICATED, grpc.StatusCode.PERMISSION_DENIED):
                self._set("reconnecting", f"enrolling again: {exc.code().name} {exc.details()}")
                raise  # the host unreachable: retried like any lost session
            log.error(
                "enrolling again was refused (%s %s): the token was already used, expired or revoked",
                exc.code().name,
                exc.details(),
            )
            if still_valid:
                return
            raise IdentityExpired(EXPIRED_MESSAGE) from exc
        except BaseException:
            self._restore_identity(moved)
            raise

    def _set_identity_aside(self) -> list[str]:
        moved = []
        for name in IDENTITY_FILES:
            path = self.dir / name
            if path.exists():
                os.replace(path, self.dir / f"{name}.expired")
                moved.append(name)
        return moved

    def _restore_identity(self, moved: list[str]) -> None:
        for name in IDENTITY_FILES:
            if name in moved:
                os.replace(self.dir / f"{name}.expired", self.dir / name)
            else:
                (self.dir / name).unlink(missing_ok=True)  # half-written by the failed enrollment

    async def session(self) -> None:
        # A laptop that slept for more than a day comes back with an expired certificate while the worker runs.
        await self._replace_expired_identity()
        if not self.builds:  # PULL_MODELS=false skips ensure_models
            await self._read_builds()
        self._set(
            "connecting" if self.state in ("starting", "pulling_models", "enrolling") else "reconnecting",
            self.last_error,
        )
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
        # A drain from the orchestrator (it was stopping: an update, a restart) lasts until this new session; a pause
        # the laptop's owner set stays. Without this, every laptop would sit paused after each update of the host.
        if self.paused and not self.paused_by_laptop and not self.stopping.is_set():
            self.paused = False
            log.info("the orchestrator is back: taking work again")
        if self._sampler is None:
            try:
                import psutil  # noqa: F401

                self._sampler = asyncio.create_task(self._sample_load())
            except ImportError:
                pass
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

    # tasks
    def _accept(self, a, stub) -> None:
        super()._accept(a, stub)
        if a.attempt_id in self.running:
            self.started[a.attempt_id] = (a.type, time.time())

    async def _execute(self, a, inp, stub) -> None:
        done, failed = self.stats["done"], self.stats["failed"]
        outcome = "handed back"
        try:
            await super()._execute(a, inp, stub)
            if self.stats["done"] > done:
                outcome = "done"
            elif self.stats["failed"] > failed:
                outcome = "failed"
        finally:
            task_type, t0 = self.started.pop(a.attempt_id, (a.type, time.time()))
            self.recent.appendleft(
                {"type": task_type, "outcome": outcome, "seconds": round(time.time() - t0, 1), "at": time.time()}
            )

    # laptop controls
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
            self.out.put_nowait(self._heartbeat_message())  # free slots and the paused flag, now

    def paused_by(self) -> str | None:
        if not self.paused:
            return None
        if self.paused_by_laptop:
            return "laptop"
        return "stopping" if self.stopping.is_set() else "orchestrator"

    def status(self) -> dict:
        now = time.time()
        battery = self._battery()
        return {
            "name": self.args.name,
            "role": self.role,
            "state": self.state,
            "state_seconds": round(now - self.state_since),
            "last_error": self.last_error,
            "paused": self.paused,
            "paused_by": self.paused_by(),
            "orchestrator": f"{self.args.orchestrator}:{self.args.port}",
            "connected_seconds": round(now - self.connected_since) if self.connected_since else None,
            "last_heartbeat_seconds": round(now - self.last_heartbeat_at) if self.last_heartbeat_at else None,
            "running": [{"type": t, "seconds": round(now - t0)} for t, t0 in self.started.values()],
            "max_concurrency": self.args.max_concurrency,
            "done": self.stats["done"],
            "failed": self.stats["failed"],
            "recent": [
                {
                    "type": r["type"],
                    "outcome": r["outcome"],
                    "seconds": r["seconds"],
                    "ago_seconds": round(now - r["at"]),
                }
                for r in self.recent
            ],
            "battery": {"level": round(battery[0]), "charging": battery[1]} if battery else None,
            "min_battery": int(os.environ.get("NODE_MIN_BATTERY", "30")),
            "model": self.args.model if self.runs_llm() else None,
            "embed_model": self.args.embed_model if self.runs_embeddings() else None,
            "build": self.builds.get(self.args.model if self.runs_llm() else self.args.embed_model),
            "hardware": self.hardware(),
            "cert_expires_in_h": round(self._cert_expires_in_h(), 1) if (self.dir / "node.crt").exists() else None,
            "agent_version": AGENT_VERSION,
            "fog_version": FOG_VERSION,
            "release": os.environ.get("FOG_BUILD") or None,
            "worker_version": os.environ.get("WORKER_VERSION") or None,
        }


def fog_parser():
    p = parser()
    p.add_argument("--status-port", type=int, default=int(os.environ.get("STATUS_PORT", 7801)))
    p.add_argument(
        "--status-host",
        default=os.environ.get("STATUS_HOST", "0.0.0.0"),
        help="0.0.0.0 inside the container; docker-compose.yml publishes it on the laptop's 127.0.0.1 only",
    )
    return p


async def _main(args) -> None:
    agent = FogAgent(args)
    log.info(
        "worker %s, release %s",
        os.environ.get("WORKER_VERSION") or "local build",
        (os.environ.get("FOG_BUILD") or "local build")[:7],
    )
    server = await serve(agent, args.status_host, args.status_port)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, agent.request_stop)
        except (NotImplementedError, RuntimeError):  # Windows event loops: Ctrl+C still raises KeyboardInterrupt
            pass
    try:
        await agent.run()
    except NodeRefused as exc:
        agent._set("expired" if isinstance(exc, IdentityExpired) else "refused", str(exc))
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
