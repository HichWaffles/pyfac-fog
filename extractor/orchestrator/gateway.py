"""gRPC node gateway (spec 01 §12–§13): Enrollment on 8444 (server TLS), NodeGateway on 8443 (mutual TLS).

Every call on 8443 is authenticated from the verified client certificate: SHA-256 fingerprint must match the
registry and the node must be neither revoked nor quarantined. Assign messages are signed by the orchestrator;
Result signatures are verified against the node's certificate key."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import logging
import time
import uuid

import grpc
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from google.protobuf.timestamp_pb2 import Timestamp

from core import signing
from core.proto import node_gateway_pb2 as pb
from core.proto import node_gateway_pb2_grpc as pbg
from orchestrator import qos
from orchestrator.pki import fingerprint, node_id_from_cert
from orchestrator.runtime import App, LiveNode

log = logging.getLogger("gateway")
SOURCE_MAX_FETCHES = 3
CHUNK = 64 * 1024


def _ts(when: dt.datetime) -> Timestamp:
    ts = Timestamp()
    ts.FromDatetime(when)
    return ts


class _Usage:
    def __init__(self, u: pb.Usage):
        self.input_tokens, self.output_tokens = u.input_tokens, u.output_tokens
        self.model, self.duration_ms, self.llm_calls = u.model, u.duration_ms, u.llm_calls or None


class EnrollmentService(pbg.EnrollmentServicer):
    def __init__(self, app: App):
        self.app = app

    async def Enroll(self, request: pb.EnrollRequest, context: grpc.aio.ServicerContext) -> pb.EnrollResponse:
        token_hash = hashlib.sha256(request.token.encode()).digest()
        caps = json.loads(request.capabilities_json or b"{}")
        peer = (context.peer() or "?").split(":")[1] if ":" in (context.peer() or "") else "?"
        self.app.traffic.note("in", "enroll", peer, "Enroll", detail="a laptop asks to join, with a one-time token")
        async with self.app.pool.acquire() as conn, conn.transaction():
            tok = await conn.fetchrow(
                """SELECT * FROM enrollment_tokens WHERE token_hash=$1 AND used_at IS NULL
                AND expires_at > now() FOR UPDATE""",
                token_hash,
            )
            if tok is None:
                await context.abort(grpc.StatusCode.UNAUTHENTICATED, "enrollment refused")
            node_id = uuid.uuid4()
            try:
                cert = self.app.pki.issue_node_cert(request.csr_pem.encode(), node_id)
            except ValueError:
                await context.abort(grpc.StatusCode.UNAUTHENTICATED, "enrollment refused")
            await conn.execute(
                """INSERT INTO nodes(id, display_name, owner, region, trust_tier, status, public_key_der,
                cert_serial, cert_sha256, cert_not_after, capabilities, agent_version)
                VALUES($1,$2,$3,$4,$5,'active',$6,$7,$8,$9,$10,$11)""",
                node_id,
                tok["display_name"],
                tok["owner"],
                tok["region"],
                tok["trust_tier"],
                cert.public_key().public_bytes(
                    serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
                ),
                cert.serial_number,
                fingerprint(cert),
                cert.not_valid_after_utc,
                caps,
                request.agent_version,
            )
            await conn.execute(
                "UPDATE enrollment_tokens SET used_at=now(), used_by_node=$2 WHERE id=$1", tok["id"], node_id
            )
            await conn.execute("INSERT INTO node_events(node_id, kind, actor) VALUES($1,'enrolled','system')", node_id)
        log.info("enrolled node %s (%s, %s)", node_id, tok["display_name"], tok["trust_tier"])
        self.app.traffic.note(
            "out",
            "enroll",
            tok["display_name"],
            "Certificate",
            status="ok",
            detail="its signed certificate and the orchestrator's keys",
        )
        return pb.EnrollResponse(
            node_id=str(node_id),
            cert_pem=cert.public_bytes(serialization.Encoding.PEM).decode(),
            ca_pem=self.app.pki.ca_pem.decode(),
            orchestrator_signing_keys=[self.app.pki.signing_public_pem],
            heartbeat_interval_s=self.app.settings.heartbeat_interval_s,
        )


class NodeGatewayService(pbg.NodeGatewayServicer):
    def __init__(self, app: App):
        self.app = app
        self.fetches: dict[str, int] = {}

    async def _authenticate(self, context: grpc.aio.ServicerContext) -> dict:
        if self.app.settings.dev_insecure_grpc:
            md = dict(context.invocation_metadata())
            if md.get("x-dev-token") != self.app.settings.dev_node_token or not md.get("x-node-id"):
                await context.abort(grpc.StatusCode.UNAUTHENTICATED, "unauthenticated")
            return await self._dev_node(md["x-node-id"], md.get("x-node-name", "dev-node"))
        pems = context.auth_context().get("x509_pem_cert")
        if not pems:
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "client certificate required")
        cert = x509.load_pem_x509_certificate(pems[0])
        node_id = node_id_from_cert(cert)
        async with self.app.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM nodes WHERE id=$1", uuid.UUID(node_id)) if node_id else None
        if row is None or bytes(row["cert_sha256"]) != fingerprint(cert):
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "unknown certificate")
        if row["status"] in ("revoked", "quarantined"):
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, row["status"])
        return dict(row)

    async def _dev_node(self, node_id: str, name: str) -> dict:
        async with self.app.pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO nodes(id, display_name, trust_tier, status) VALUES($1,$2,'trusted','active')
                ON CONFLICT (id) DO NOTHING""",
                uuid.UUID(node_id),
                name,
            )
            return dict(await conn.fetchrow("SELECT * FROM nodes WHERE id=$1", uuid.UUID(node_id)))

    async def Renew(self, request: pb.RenewRequest, context: grpc.aio.ServicerContext) -> pb.RenewResponse:
        node = await self._authenticate(context)
        self.app.traffic.note(
            "in", "renew", node["display_name"], "Renew", detail="a new certificate before the old one expires"
        )
        cert = self.app.pki.issue_node_cert(request.csr_pem.encode(), node["id"])
        async with self.app.pool.acquire() as conn:
            await conn.execute(
                """UPDATE nodes SET cert_serial=$2, cert_sha256=$3, cert_not_after=$4, public_key_der=$5
                WHERE id=$1""",
                node["id"],
                cert.serial_number,
                fingerprint(cert),
                cert.not_valid_after_utc,
                cert.public_key().public_bytes(
                    serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
                ),
            )
        return pb.RenewResponse(
            cert_pem=cert.public_bytes(serialization.Encoding.PEM).decode(), not_after=_ts(cert.not_valid_after_utc)
        )

    async def FetchSource(self, request: pb.FetchSourceRequest, context: grpc.aio.ServicerContext):
        node = await self._authenticate(context)
        self.app.traffic.note(
            "in", "source", node["display_name"], "FetchSource", detail="the scanned file of a task it runs"
        )
        async with self.app.pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT j.blob_key, j.content_type, j.source_sha256 FROM task_attempts a
                JOIN tasks t ON t.id = a.task_id JOIN jobs j ON j.id = t.job_id
                WHERE a.id=$1 AND a.node_id=$2 AND a.outcome='active' AND t.type='ingest'""",
                uuid.UUID(request.attempt_id),
                node["id"],
            )
        count = self.fetches.get(request.attempt_id, 0) + 1
        self.fetches[request.attempt_id] = count
        if row is None:
            await context.abort(grpc.StatusCode.NOT_FOUND, "not found")
        if count > SOURCE_MAX_FETCHES:
            await context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "fetch limit reached")
        data = await self.app.blobs.get(row["blob_key"])
        await self.app.heartbeat(str(node["id"]), [request.attempt_id])
        for i, start in enumerate(range(int(request.offset), len(data), CHUNK)):
            chunk = pb.SourceChunk(data=data[start : start + CHUNK])
            if i == 0:
                chunk.total_size, chunk.content_type, chunk.sha256_hex = (
                    len(data),
                    row["content_type"],
                    row["source_sha256"],
                )
            yield chunk

    async def Session(self, request_iterator, context: grpc.aio.ServicerContext):
        node = await self._authenticate(context)
        node_id = str(node["id"])
        first = await request_iterator.__anext__()
        if not first.HasField("hello"):
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "first message must be Hello")
        caps = json.loads(first.hello.capabilities_json or b"{}")
        caps, narrowed = qos.embedding_compatible(
            caps, self.app.settings.embed_model, self.app.settings.embed_dim, self.app.embed_digest
        )
        if narrowed:
            log.warning("node %s (%s): %s", node["display_name"], node_id[:8], narrowed)
        caps, no_llm = qos.llm_compatible(caps, self.app.llm_quantizations)
        if no_llm:
            log.warning("node %s (%s): %s", node["display_name"], node_id[:8], no_llm)
        caps, outdated = qos.worker_compatible(caps, self.app.settings.worker_version)
        if outdated:
            log.warning("node %s (%s): %s", node["display_name"], node_id[:8], outdated)
        public_key = (
            serialization.load_der_public_key(bytes(node["public_key_der"])) if node.get("public_key_der") else None
        )
        old = self.app.nodes.get(node_id)
        if old:
            old.status = "suspect"  # nothing more goes to the old session
            old.queue.put_nowait(("abort", None))
        view = qos.NodeView(
            id=node_id,
            trust_tier=node["trust_tier"],
            capabilities=caps,
            max_concurrency=int(caps.get("max_concurrency", 1)),
            stats=self.app.stats_for(node_id),
            presence=self.app.presence_for(node_id),
        )
        if reset := qos.reconcile_models(view):
            log.info(
                "node %s (%s) runs another model: its history for %s starts again",
                node["display_name"],
                node_id[:8],
                ", ".join(sorted(reset)),
            )
        view.presence.decay(time.time())
        view.presence.sessions += 1
        live = LiveNode(
            view=view,
            queue=asyncio.Queue(),
            public_key=public_key,
            session_id=str(uuid.uuid4()),
            name=node["display_name"],
        )
        async with self.app.pool.acquire() as conn:
            await conn.execute(
                "UPDATE nodes SET capabilities=$2, agent_version=$3, last_seen_at=now() WHERE id=$1",
                node["id"],
                caps,
                first.hello.agent_version,
            )
            active = {
                str(r["id"])
                for r in await conn.fetch(
                    "SELECT id FROM task_attempts WHERE node_id=$1 AND outcome='active'", node["id"]
                )
            }
        listed = set(first.hello.in_flight)
        for lost in active - listed:  # reconciliation (spec 01 §12.4)
            await self.app.fail(lost, "lost_on_reconnect", "node reconnected without this attempt", outcome="timeout")
        view.active = len(active & listed)
        # Registered only after reconciliation: an attempt assigned in between would be failed as lost.
        self.app.nodes[node_id] = live
        log.info("node %s (%s) connected: %s", node["display_name"], node_id[:8], caps.get("task_types"))
        self.app.traffic.note(
            "in",
            "session",
            live.name,
            "Hello",
            detail=f"session opened; runs {', '.join(caps.get('task_types') or [])}",
        )
        self.app.traffic.note("out", "session", live.name, "Welcome", detail="accepted")
        yield pb.OrchestratorMessage(
            id=str(uuid.uuid4()),
            welcome=pb.Welcome(
                node_id=node_id,
                heartbeat_interval_s=self.app.settings.heartbeat_interval_s,
                cancel=sorted(listed - active),
            ),
        )
        self.app.wake.set()
        reader = asyncio.create_task(self._read(request_iterator, live, node_id))
        pinger = asyncio.create_task(self._ping(live))
        try:
            while True:
                kind, payload = await live.queue.get()
                if kind == "abort":
                    return
                if kind == "assign":
                    message = self._assign(*payload)
                    self.app.traffic.note(
                        "out",
                        "session",
                        live.name,
                        "Assign",
                        task=payload[1]["type"],
                        size=len(message.assign.input_json),
                        detail=f"attempt {payload[0][:8]}, signed",
                    )
                    yield message
                elif kind == "cancel":
                    self.app.traffic.note(
                        "out", "session", live.name, "Cancel", detail=f"attempt {payload[0][:8]}: {payload[1]}"
                    )
                    yield pb.OrchestratorMessage(
                        id=str(uuid.uuid4()), cancel=pb.Cancel(attempt_id=payload[0], reason=payload[1])
                    )
                elif kind == "ping":
                    self.app.traffic.note("out", "session", live.name, "Ping", routine=True)
                    yield pb.OrchestratorMessage(id=str(uuid.uuid4()), ping=pb.Ping(nonce=payload))
                elif kind == "drain":
                    self.app.traffic.note(
                        "out", "session", live.name, "Drain", detail="finish what you run, take nothing new"
                    )
                    yield pb.OrchestratorMessage(id=str(uuid.uuid4()), drain=pb.Drain())
                elif kind == "closed":
                    return
        finally:
            reader.cancel()
            pinger.cancel()
            live.closed = True
            self.app.traffic.note("in", "session", live.name, "Session ended")
            self.app.end_session(live)
            if self.app.nodes.get(node_id) is live:
                live.status = "suspect"
                log.info("node %s session ended", node_id[:8])

    def _assign(self, attempt_id: str, task, inp: dict, deadline_iso: str) -> pb.OrchestratorMessage:
        deadline = _ts(dt.datetime.fromisoformat(deadline_iso))
        payload = signing.assign_payload(
            attempt_id,
            task["id"],
            task["type"],
            self.app.settings.pipeline_version,
            inp,
            signing.deadline_iso(deadline),
        )
        return pb.OrchestratorMessage(
            id=str(uuid.uuid4()),
            assign=pb.Assign(
                attempt_id=attempt_id,
                task_id=task["id"],
                type=task["type"],
                pipeline_version=self.app.settings.pipeline_version,
                input_json=json.dumps(inp).encode(),
                exec_deadline=deadline,
                signature=signing.sign(self.app.pki.signing_key, payload) if self.app.pki else b"",
            ),
        )

    async def _ping(self, live: LiveNode) -> None:
        while True:
            await asyncio.sleep(5)
            nonce = uuid.uuid4().hex
            live.ping_sent[nonce] = time.perf_counter()
            live.queue.put_nowait(("ping", nonce))

    async def _read(self, request_iterator, live: LiveNode, node_id: str) -> None:
        try:
            async for msg in request_iterator:
                which = msg.WhichOneof("body")
                if which == "heartbeat":
                    hb = msg.heartbeat
                    live.view.reported_free = hb.free_slots
                    live.view.util = max(hb.util.cpu, hb.util.gpu)
                    live.view.paused = hb.paused
                    if hb.HasField("battery"):
                        live.view.battery_level, live.view.charging = hb.battery.level, hb.battery.charging
                    await self.app.heartbeat(node_id, list(hb.in_flight))
                    self.app.traffic.note(
                        "in",
                        "session",
                        live.name,
                        "Heartbeat",
                        routine=True,
                        detail=f"{hb.free_slots} free, {len(hb.in_flight)} running{', paused' if hb.paused else ''}",
                    )
                    self.app.wake.set()
                elif which == "ack":
                    self.app.traffic.note(
                        "in", "session", live.name, "Ack", detail=f"attempt {msg.ack.attempt_id[:8]} started"
                    )
                    await self.app.ack(node_id, msg.ack.attempt_id)
                elif which == "pong":
                    sent = live.ping_sent.pop(msg.pong.nonce, None)
                    if sent:
                        live.view.rtt_ms = qos.ewma(live.view.rtt_ms, (time.perf_counter() - sent) * 1000, 0.3)
                    self.app.traffic.note(
                        "in",
                        "session",
                        live.name,
                        "Pong",
                        routine=True,
                        ms=(time.perf_counter() - sent) * 1000 if sent else None,
                    )
                elif which == "result":
                    self.app.traffic.note(
                        "in",
                        "session",
                        live.name,
                        "Result",
                        size=len(msg.result.output_json),
                        ms=msg.result.usage.duration_ms or None,
                        detail=f"attempt {msg.result.attempt_id[:8]}, signed",
                    )
                    await self._result(msg.result, live, node_id)
                elif which == "fail":
                    self.app.traffic.note(
                        "in",
                        "session",
                        live.name,
                        "Fail",
                        status=msg.fail.code,
                        detail=f"attempt {msg.fail.attempt_id[:8]}",
                    )
                    await self.app.fail(msg.fail.attempt_id, msg.fail.code, msg.fail.detail)
                live.last_seen = time.time()
        except (grpc.aio.AioRpcError, asyncio.CancelledError):
            pass
        except Exception:
            log.exception("session reader for %s failed", node_id[:8])
        finally:
            live.queue.put_nowait(("closed", None))

    async def _result(self, r: pb.Result, live: LiveNode, node_id: str) -> None:
        try:
            output = json.loads(r.output_json)
        except ValueError:
            await self.app.fail(r.attempt_id, "invalid", "output is not JSON", outcome="invalid")
            return
        if live.public_key is not None:
            digest = signing.output_sha256(output)
            if digest != r.output_sha256 or not signing.verify(
                live.public_key, r.signature, signing.result_payload(r.attempt_id, r.task_id, digest)
            ):
                log.error("bad result signature from node %s: quarantining", node_id[:8])
                async with self.app.pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE nodes SET status='quarantined', status_reason='bad_signature' WHERE id=$1",
                        uuid.UUID(node_id),
                    )
                live.status = "quarantined"
                await self.app.fail(r.attempt_id, "invalid", "bad_signature", outcome="invalid")
                live.queue.put_nowait(("abort", None))
                return
        await self.app.accept(
            r.attempt_id, output, usage=_Usage(r.usage), duration_ms=r.usage.duration_ms, node_id=node_id
        )


async def start_grpc(app: App) -> list[grpc.aio.Server]:
    s = app.settings
    options = [
        ("grpc.max_receive_message_length", 4 * 1024 * 1024),
        ("grpc.max_send_message_length", 4 * 1024 * 1024),
        ("grpc.keepalive_time_ms", 20000),
        ("grpc.keepalive_timeout_ms", 10000),
        ("grpc.http2.min_ping_interval_without_data_ms", 15000),
        ("grpc.keepalive_permit_without_calls", 1),
    ]
    gateway = grpc.aio.server(options=options)
    pbg.add_NodeGatewayServicer_to_server(NodeGatewayService(app), gateway)
    if s.dev_insecure_grpc:
        gateway.add_insecure_port(f"{s.grpc_host}:{s.grpc_port}")
        servers = [gateway]
    else:
        creds = grpc.ssl_server_credentials(
            [(app.pki.server_key_pem, app.pki.server_cert_pem)],
            root_certificates=app.pki.ca_pem,
            require_client_auth=True,
        )
        gateway.add_secure_port(f"{s.grpc_host}:{s.grpc_port}", creds)
        enroll = grpc.aio.server(options=options)
        pbg.add_EnrollmentServicer_to_server(EnrollmentService(app), enroll)
        enroll.add_secure_port(
            f"{s.grpc_host}:{s.grpc_enroll_port}",
            grpc.ssl_server_credentials([(app.pki.server_key_pem, app.pki.server_cert_pem)]),
        )
        servers = [gateway, enroll]
    for srv in servers:
        await srv.start()
    return servers
