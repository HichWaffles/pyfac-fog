"""The laptop node agent (README §8, spec 01 §12–§13).

    python -m node.agent --orchestrator localhost --name hich-laptop --enroll-token <token> --ca data/pki/ca.crt

On a laptop it normally runs in Docker (node/Dockerfile, node/docker-compose.yml): every flag also reads an
environment variable. First run: generates a P-256 key, enrolls (port 8444) and stores key + certificate under --data-dir. Then it keeps
one mutual-TLS Session open (port 8443): heartbeats, verified Assigns, local execution with Ollama, signed Results.
--simulate-* flags make a laptop slow or flaky for the QoS benchmarks."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import random
import signal
import time
import uuid
from pathlib import Path

import grpc
import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from core import signing
from core.handlers import Context
from core.llm.ollama import OllamaClient, OllamaEmbedder
from core.proto import node_gateway_pb2 as pb
from core.proto import node_gateway_pb2_grpc as pbg
from core.registry import run_task
from core.text.file_type import DOCX_MIME, PDF_MIME

log = logging.getLogger("node")
AGENT_VERSION = "1.0.0"
OPTIONS = [
    ("grpc.keepalive_time_ms", 20000),
    ("grpc.keepalive_timeout_ms", 10000),
    ("grpc.keepalive_permit_without_calls", 1),
    ("grpc.max_receive_message_length", 4 * 1024 * 1024),
    ("grpc.max_send_message_length", 4 * 1024 * 1024),
]


class NodeRefused(Exception):
    """The orchestrator refused this node (revoked, quarantined or unknown certificate)."""


class GrpcSource:
    """Streams the scanned CV for an ingest attempt and verifies its SHA-256 before anything parses it."""

    def __init__(self, stub: pbg.NodeGatewayStub, attempt_id: str, expected_sha: str):
        self.stub, self.attempt_id, self.expected_sha = stub, attempt_id, expected_sha

    async def read(self) -> bytes:
        data = bytearray()
        async for chunk in self.stub.FetchSource(pb.FetchSourceRequest(attempt_id=self.attempt_id)):
            data.extend(chunk.data)
        if hashlib.sha256(data).hexdigest() != self.expected_sha:
            raise RuntimeError("source_unavailable: SHA-256 mismatch")
        return bytes(data)


class Agent:
    def __init__(self, args, *, llm=None, embedder=None):
        self.args = args
        self.dir = Path(args.data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.llm = llm or OllamaClient(args.model, args.ollama_url)
        self.embedder = embedder or OllamaEmbedder(
            args.embed_model, 256, base_url=args.ollama_url, keep_alive=args.embed_keep_alive
        )
        self.slots = asyncio.Semaphore(args.max_concurrency)
        self.running: dict[str, asyncio.Task] = {}
        self.out: asyncio.Queue = asyncio.Queue()
        self.signing_keys: list = []
        self.paused = False
        self.stats = {"done": 0, "failed": 0}
        self._renewed_at = 0.0
        self._seq = 0
        self._call = None
        self.stopping = asyncio.Event()

    def _options(self) -> list:
        name = self.args.tls_server_name
        return OPTIONS + ([("grpc.ssl_target_name_override", name)] if name and name != self.args.orchestrator else [])

    def task_types(self) -> list[str]:
        return [t.strip() for t in self.args.task_types.split(",") if t.strip()]

    def runs_embeddings(self) -> bool:
        return any(t == "link_embed" or t.startswith("embed.") for t in self.task_types())

    def runs_llm(self) -> bool:
        """Every task type other than the embedding ones calls the LLM or reads documents."""
        return any(not (t == "link_embed" or t.startswith("embed.")) for t in self.task_types())

    def capabilities(self) -> dict:
        # A node advertises only what it runs: the LLM worker image has no embedder, the embedding image no LLM.
        caps = {
            "task_types": self.task_types(),
            "max_concurrency": self.args.max_concurrency,
            "power": "battery" if self._battery() else "mains",
        }
        if self.runs_llm():
            caps["llm"] = {"model": self.args.model, "context_tokens": 16384, "structured_output": True}
            caps["documents"] = {
                "formats": [PDF_MIME, DOCX_MIME],
                "max_bytes": 8 * 1024 * 1024,
                "ocr_languages": ["eng", "fra"],
            }
        if self.runs_embeddings():
            # The embedder this agent actually holds: the orchestrator refuses embedding work from another model.
            caps["embedder"] = {
                "model": getattr(self.embedder, "model_id", self.args.embed_model),
                "dim": getattr(self.embedder, "dim", 256),
            }
        return caps

    # ── identity ──────────────────────────────────────────────────────
    def _key(self) -> ec.EllipticCurvePrivateKey:
        path = self.dir / "node.key"
        if not path.exists():
            key = ec.generate_private_key(ec.SECP256R1())
            path.write_bytes(
                key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )
            )
        return serialization.load_pem_private_key(path.read_bytes(), password=None)

    def _csr(self, key) -> str:
        return (
            x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, self.args.name)]))
            .sign(key, hashes.SHA256())
            .public_bytes(serialization.Encoding.PEM)
            .decode()
        )

    async def enroll(self) -> None:
        if (self.dir / "node.crt").exists():
            self.signing_keys = [signing.load_public_pem(p) for p in json.loads((self.dir / "keys.json").read_text())]
            return
        if not self.args.enroll_token:
            raise SystemExit("not enrolled yet: pass --enroll-token")
        ca = Path(self.args.ca).read_bytes()
        creds = grpc.ssl_channel_credentials(root_certificates=ca)
        async with grpc.aio.secure_channel(
            f"{self.args.orchestrator}:{self.args.enroll_port}", creds, options=self._options()
        ) as ch:
            resp = await pbg.EnrollmentStub(ch).Enroll(
                pb.EnrollRequest(
                    token=self.args.enroll_token,
                    csr_pem=self._csr(self._key()),
                    capabilities_json=json.dumps(self.capabilities()).encode(),
                    agent_version=AGENT_VERSION,
                )
            )
        (self.dir / "node.crt").write_text(resp.cert_pem)
        (self.dir / "ca.crt").write_text(resp.ca_pem)
        (self.dir / "keys.json").write_text(json.dumps(list(resp.orchestrator_signing_keys)))
        self.signing_keys = [signing.load_public_pem(p) for p in resp.orchestrator_signing_keys]
        log.info("enrolled as node %s", resp.node_id)

    def _channel(self) -> grpc.aio.Channel:
        target = f"{self.args.orchestrator}:{self.args.port}"
        if self.args.insecure_dev:
            return grpc.aio.insecure_channel(target, options=self._options())
        key = self._key().private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        creds = grpc.ssl_channel_credentials(
            root_certificates=(self.dir / "ca.crt").read_bytes(),
            private_key=key,
            certificate_chain=(self.dir / "node.crt").read_bytes(),
        )
        return grpc.aio.secure_channel(target, creds, options=self._options())

    def _metadata(self):
        if not self.args.insecure_dev:
            return None
        node_id = self.dir / "dev_node_id"
        if not node_id.exists():
            node_id.write_text(str(uuid.uuid4()))
        return (
            ("x-dev-token", self.args.dev_token),
            ("x-node-id", node_id.read_text().strip()),
            ("x-node-name", self.args.name),
        )

    # ── session ───────────────────────────────────────────────────────
    async def ensure_models(self) -> None:
        """Waits for Ollama and pulls missing models, so a fresh laptop container is ready without manual steps."""
        async with httpx.AsyncClient(base_url=self.args.ollama_url.rstrip("/"), timeout=None) as http:
            delay = 2.0
            while True:
                try:
                    have = {m["name"] for m in (await http.get("/api/tags")).json().get("models", [])}
                    break
                except (httpx.HTTPError, ValueError):
                    log.warning("waiting for Ollama at %s", self.args.ollama_url)
                    await asyncio.sleep(delay)
                    delay = min(30.0, delay * 1.5)
            needed = ([self.args.model] if self.runs_llm() else []) + (
                [self.args.embed_model] if self.runs_embeddings() else []
            )
            for model in needed:
                if model in have or f"{model}:latest" in have:
                    continue
                log.info("pulling %s (first start only)", model)
                last = -1
                async with http.stream("POST", "/api/pull", json={"model": model, "stream": True}) as resp:
                    async for line in resp.aiter_lines():
                        event = json.loads(line) if line.strip() else {}
                        if "error" in event:
                            raise SystemExit(f"cannot pull {model}: {event['error']}")
                        if event.get("total"):
                            pct = int(100 * event.get("completed", 0) / event["total"])
                            if pct // 10 != last:
                                last = pct // 10
                                log.info("  %s %s %d%%", model, event.get("status", ""), pct)
                log.info("pulled %s", model)

    def request_stop(self) -> None:
        """SIGTERM (docker stop): take no more work and hand running attempts back (spec 01 §13.5)."""
        if self.stopping.is_set():
            return
        log.info("stopping: handing %d attempt(s) back", len(self.running))
        self.stopping.set()
        self.paused = True
        for attempt_id in list(self.running):
            self._cancel(attempt_id)
            self.out.put_nowait(
                pb.NodeMessage(
                    id=str(uuid.uuid4()),
                    fail=pb.Fail(attempt_id=attempt_id, code="released", detail="node shutting down"),
                )
            )
        self.out.put_nowait(self._heartbeat_message())
        asyncio.get_running_loop().call_later(5.0, self._force_close)

    def _force_close(self) -> None:
        if self._call is not None and not self._call.done():
            self._call.cancel()  # the orchestrator never closed the session

    async def run(self) -> None:
        if self.args.pull_models:
            await self.ensure_models()
        if not self.args.insecure_dev:
            await self.enroll()
        backoff = 1.0
        while not self.stopping.is_set():
            try:
                await self.session()
                backoff = 1.0
                if self.stopping.is_set():
                    return
            except NodeRefused:
                raise  # e.g. an identity a subclass found unusable: no retrying
            except grpc.aio.AioRpcError as exc:
                if exc.code() in (grpc.StatusCode.PERMISSION_DENIED, grpc.StatusCode.UNAUTHENTICATED):
                    raise NodeRefused(f"orchestrator refused this node: {exc.code().name} {exc.details()}") from exc
                log.warning("session lost (%s); reconnecting in %.0fs", exc.code().name, backoff)
            except Exception:
                log.exception("session failed; reconnecting in %.0fs", backoff)
            await asyncio.sleep(backoff * random.uniform(0.8, 1.2))
            backoff = min(60.0, backoff * 2)

    def _cert_expires_in_h(self) -> float:
        cert = x509.load_pem_x509_certificate((self.dir / "node.crt").read_bytes())
        return (cert.not_valid_after_utc.timestamp() - time.time()) / 3600

    async def _renew_if_needed(self, stub: pbg.NodeGatewayStub) -> bool:
        """Certificates last 24 h: renew with a fresh key when < RENEW_BELOW_H remain (spec 01 §13.2)."""
        if self.args.insecure_dev or self._cert_expires_in_h() > self.args.renew_below_h:
            return False
        if time.time() - self._renewed_at < 600:  # never loop on renewals (e.g. a threshold above the TTL)
            return False
        new_key = ec.generate_private_key(ec.SECP256R1())
        resp = await stub.Renew(pb.RenewRequest(csr_pem=self._csr(new_key)))
        key_pem = new_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        (self.dir / "node.key.new").write_bytes(key_pem)
        (self.dir / "node.crt.new").write_text(resp.cert_pem)
        os.replace(self.dir / "node.key.new", self.dir / "node.key")
        os.replace(self.dir / "node.crt.new", self.dir / "node.crt")
        self._renewed_at = time.time()
        log.info("certificate renewed (valid %.1f h)", self._cert_expires_in_h())
        return True

    def _battery(self) -> tuple[float, bool] | None:
        if self.args.simulate_battery is not None:
            return self.args.simulate_battery, False
        try:
            import psutil

            b = psutil.sensors_battery()
        except Exception:
            return None
        return (float(b.percent), bool(b.power_plugged)) if b else None

    async def session(self) -> None:
        async with self._channel() as channel:
            stub = pbg.NodeGatewayStub(channel)
            if await self._renew_if_needed(stub):
                return  # reconnect with the new key and certificate
            self.out = asyncio.Queue()
            self.out.put_nowait(
                pb.NodeMessage(
                    id=str(uuid.uuid4()),
                    hello=pb.Hello(
                        agent_version=AGENT_VERSION,
                        capabilities_json=json.dumps(self.capabilities()).encode(),
                        in_flight=list(self.running),
                    ),
                )
            )

            async def outgoing():
                while True:
                    msg = await self.out.get()
                    yield msg
                    if self.stopping.is_set() and self.out.empty():
                        # Half-close: the orchestrator reads everything sent so far (the 'released' Fails), then
                        # ends the session itself. Cancelling the call instead could drop those last messages.
                        return

            call = self._call = stub.Session(outgoing(), metadata=self._metadata())
            heartbeat = None
            try:
                async for msg in call:
                    kind = msg.WhichOneof("body")
                    if kind == "welcome":
                        for attempt in msg.welcome.cancel:
                            self._cancel(attempt)
                        log.info(
                            "connected as %s (heartbeat %ss)", msg.welcome.node_id[:8], msg.welcome.heartbeat_interval_s
                        )
                        heartbeat = asyncio.create_task(self._heartbeats(msg.welcome.heartbeat_interval_s or 10))
                    elif kind == "assign":
                        self._accept(msg.assign, stub)
                    elif kind == "cancel":
                        self._cancel(msg.cancel.attempt_id)
                    elif kind == "ping":
                        self.out.put_nowait(pb.NodeMessage(id=str(uuid.uuid4()), pong=pb.Pong(nonce=msg.ping.nonce)))
                    elif kind == "drain":
                        self.paused = True
            except asyncio.CancelledError:
                if not self.stopping.is_set():
                    raise
            finally:
                if heartbeat:
                    heartbeat.cancel()

    def _heartbeat_message(self) -> pb.NodeMessage:
        self._seq += 1
        free = 0 if self.paused else max(0, self.args.max_concurrency - len(self.running))
        hb = pb.Heartbeat(
            seq=self._seq,
            free_slots=free,
            in_flight=list(self.running),
            paused=self.paused,
            util=pb.Utilisation(cpu=0.0, gpu=0.0, ram=0.0),
        )
        if battery := self._battery():
            hb.battery.level, hb.battery.charging = battery
        return pb.NodeMessage(id=str(uuid.uuid4()), heartbeat=hb)

    async def _heartbeats(self, interval: int) -> None:
        while True:
            self.out.put_nowait(self._heartbeat_message())
            if self.args.health_file:  # the container healthcheck reads its age
                Path(self.args.health_file).touch()
            await asyncio.sleep(interval)

    def _accept(self, a: pb.Assign, stub) -> None:
        if self.stopping.is_set():
            self.out.put_nowait(
                pb.NodeMessage(
                    id=str(uuid.uuid4()),
                    fail=pb.Fail(attempt_id=a.attempt_id, code="released", detail="node shutting down"),
                )
            )
            return
        inp = json.loads(a.input_json)
        payload = signing.assign_payload(
            a.attempt_id, a.task_id, a.type, a.pipeline_version, inp, signing.deadline_iso(a.exec_deadline)
        )
        if not self.args.insecure_dev and not any(signing.verify(k, a.signature, payload) for k in self.signing_keys):
            log.error("rejected an unsigned or wrongly signed Assign for %s", a.attempt_id)
            self.out.put_nowait(
                pb.NodeMessage(
                    id=str(uuid.uuid4()),
                    fail=pb.Fail(attempt_id=a.attempt_id, code="unsupported", detail="bad orchestrator signature"),
                )
            )
            return
        self.out.put_nowait(pb.NodeMessage(id=str(uuid.uuid4()), ack=pb.Ack(attempt_id=a.attempt_id)))
        self.running[a.attempt_id] = asyncio.create_task(self._execute(a, inp, stub))

    def _cancel(self, attempt_id: str) -> None:
        task = self.running.pop(attempt_id, None)
        if task:
            task.cancel()

    async def _execute(self, a: pb.Assign, inp: dict, stub) -> None:
        try:
            async with self.slots:
                ctx = Context(
                    llm=self.llm,
                    embedder=self.embedder,
                    source=GrpcSource(stub, a.attempt_id, inp.get("source", {}).get("sha256", "")),
                )
                if self.args.simulate_latency_ms:
                    await asyncio.sleep(self.args.simulate_latency_ms / 1000 * random.uniform(0.8, 1.2))
                if self.args.simulate_failure_rate and random.random() < self.args.simulate_failure_rate:
                    result = None
                    msg = pb.Fail(attempt_id=a.attempt_id, code="model_error", detail="simulated failure")
                else:
                    result = await run_task(a.type, inp, ctx)
                    msg = None
            if result is not None and result.error_code:
                msg = pb.Fail(attempt_id=a.attempt_id, code=result.error_code, detail=(result.error_detail or "")[:300])
            if msg is not None:
                self.stats["failed"] += 1
                self.out.put_nowait(pb.NodeMessage(id=str(uuid.uuid4()), fail=msg))
                return
            digest = signing.output_sha256(result.output)
            key = self._key() if not self.args.insecure_dev else None
            self.out.put_nowait(
                pb.NodeMessage(
                    id=str(uuid.uuid4()),
                    result=pb.Result(
                        attempt_id=a.attempt_id,
                        task_id=a.task_id,
                        output_json=json.dumps(result.output).encode(),
                        usage=pb.Usage(
                            input_tokens=result.input_tokens,
                            output_tokens=result.output_tokens,
                            model=result.model,
                            duration_ms=result.duration_ms,
                            llm_calls=result.llm_calls,
                        ),
                        output_sha256=digest,
                        signature=signing.sign(key, signing.result_payload(a.attempt_id, a.task_id, digest))
                        if key
                        else b"",
                    ),
                )
            )
            self.stats["done"] += 1
        except asyncio.CancelledError:
            pass
        finally:
            self.running.pop(a.attempt_id, None)


def _env(name: str, default=None):
    return os.environ.get(name) or default


def _flag(name: str) -> bool:
    return os.environ.get(name, "").lower() in ("1", "true", "yes")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m node.agent")
    p.add_argument("--orchestrator", default=_env("ORCHESTRATOR_HOST", "localhost"))
    p.add_argument("--port", type=int, default=int(_env("ORCHESTRATOR_PORT", 8443)))
    p.add_argument("--enroll-port", type=int, default=int(_env("ORCHESTRATOR_ENROLL_PORT", 8444)))
    p.add_argument(
        "--tls-server-name",
        default=_env("TLS_SERVER_NAME"),
        help="name to check in the orchestrator certificate when it differs from --orchestrator",
    )
    p.add_argument("--name", default=_env("NODE_NAME", _env("COMPUTERNAME", "laptop")))
    p.add_argument("--data-dir", default=_env("NODE_DATA_DIR", "data/node"))
    p.add_argument("--enroll-token", default=_env("ENROLLMENT_TOKEN"))
    p.add_argument(
        "--ca",
        default=_env("ORCHESTRATOR_CA", "data/pki/ca.crt"),
        help="orchestrator CA, for the first (enrollment) connection",
    )
    p.add_argument("--ollama-url", default=_env("OLLAMA_URL", "http://127.0.0.1:11434"))
    p.add_argument("--model", default=_env("MODEL", "qwen3:4b"))
    p.add_argument("--embed-model", default=_env("EMBED_MODEL", "qwen3-embedding:0.6b"))
    # Unloaded after each call so the LLM keeps the whole GPU (a laptop GPU rarely holds both).
    p.add_argument("--embed-keep-alive", default=_env("EMBED_KEEP_ALIVE", "0"))
    p.add_argument(
        "--pull-models",
        action="store_true",
        default=_flag("PULL_MODELS"),
        help="wait for Ollama and pull missing models before connecting",
    )
    p.add_argument("--max-concurrency", type=int, default=int(_env("MAX_CONCURRENCY", 1)))
    p.add_argument(
        "--task-types",
        default=_env(
            "TASK_TYPES",
            "ingest,segment,one_shot,extract.*,merge,summarize.*,review,cleanup,place,link_skills,embed.*,link_embed,"
            "offer_split,offer_extract",
        ),
    )
    p.add_argument("--health-file", default=_env("HEALTH_FILE"))
    p.add_argument("--insecure-dev", action="store_true", help="plaintext gRPC + shared dev token (one machine only)")
    p.add_argument("--dev-token", default="dev-token")
    p.add_argument("--simulate-latency-ms", type=int, default=int(_env("SIMULATE_LATENCY_MS", 0)))
    p.add_argument("--simulate-failure-rate", type=float, default=float(_env("SIMULATE_FAILURE_RATE", 0.0)))
    p.add_argument("--simulate-battery", type=float, default=None)
    p.add_argument("--renew-below-h", type=float, default=8.0, help="renew the certificate when fewer hours remain")
    return p


async def _main(args) -> None:
    agent = Agent(args)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, agent.request_stop)
        except (NotImplementedError, RuntimeError):  # Windows event loops: Ctrl+C still raises KeyboardInterrupt
            pass
    await agent.run()


def main() -> None:
    args = parser().parse_args()
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s {args.name} %(levelname)s %(message)s")
    try:
        asyncio.run(_main(args))
    except NodeRefused as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
