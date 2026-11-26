"""`python -m orchestrator`: HTTP API, gRPC node ports and the leader runtime in one process (spec 01 §3)."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys

import uvicorn

from orchestrator.admin import (
    SPONSOR_RECRUIT_GRANTS,
    STUDENT_RECRUIT_GRANTS,
    ensure_admin_role,
    ensure_orchestrator_role,
    grant_student_search,
)
from orchestrator.api import build_api
from orchestrator.db import create_pool
from orchestrator.gateway import start_grpc
from orchestrator.models import make_embedder, make_llm
from orchestrator.ontology import index_status
from orchestrator.pki import PKI
from orchestrator.runtime import App
from orchestrator.settings import Settings

LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def local_models(s: Settings):
    """The LLM and the embedder, each from its own backend (orchestrator/models.py)."""
    return make_llm(s), make_embedder(s)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # The Azure SDK logs every request and its headers at INFO: the inbox polls the queue every few seconds, which
    # buried everything else (300 log lines were two minutes). Its warnings and errors still show.
    logging.getLogger("azure").setLevel(logging.WARNING)
    s = Settings()
    if s.mode == "fog" and s.scan_mode != "clamd":
        sys.exit("SCAN_MODE=off is for local development only and is refused in fog mode")
    if not s.api_key and s.api_host not in LOOPBACK:
        # Without API_KEY the HTTP API answers anyone: only on this machine (the default host), never in a container.
        sys.exit(f"API_KEY is empty but the API listens on {s.api_host}: set API_KEY, or API_HOST=127.0.0.1 locally")
    pool = await create_pool(s.database_url)
    if s.orchestrator_db_password:
        # After the migrations (create_pool runs them), so the new login owns everything they made.
        try:
            if await ensure_orchestrator_role(pool, s.orchestrator_db_password):
                logging.getLogger("orchestrator").info("pyfac_orchestrator is ready: point DATABASE_URL at it")
        except Exception:
            logging.getLogger("orchestrator").exception("could not hand the schema to pyfac_orchestrator")
    if s.admin_db_password:
        # Before anything that can stop startup: the admin dashboard reads the database with this login, and is how
        # you see that the extractor is down.
        try:
            await ensure_admin_role(pool, s.admin_db_password)
        except Exception:
            logging.getLogger("orchestrator").exception("could not set the admin app's database login (pyfac_admin)")
    if s.data_api_db_password:
        try:
            await ensure_admin_role(pool, s.data_api_db_password, "pyfac_data_api")
        except Exception:
            logging.getLogger("orchestrator").exception("could not set the data API's database login (pyfac_data_api)")
        try:
            if not await grant_student_search(pool):
                logging.getLogger("orchestrator").info("no pyfac student tables here: the data API searches CVs only")
        except Exception:
            logging.getLogger("orchestrator").exception("could not let the data API search the site's students")
    if s.retrieval_db_password:
        try:
            await ensure_admin_role(pool, s.retrieval_db_password, "pyfac_retrieval")
            await grant_student_search(pool, STUDENT_RECRUIT_GRANTS)
            await grant_student_search(pool, SPONSOR_RECRUIT_GRANTS, ("pyfac.sponsors",))
        except Exception:
            logging.getLogger("orchestrator").exception(
                "could not set pyfac-retrieval's database login (pyfac_retrieval)"
            )
    status = await index_status(pool, s.embed_model)
    if not status["ready"]:
        sys.exit(
            f"ESCO linking is always on, but the ontology is not ready ({status}). Run:\n"
            "  python -m orchestrator.cli ontology import --esco <zips> --custom data/ontology/it_skills.json\n"
            "  python -m orchestrator.cli ontology index"
        )
    llm, embedder = local_models(s) if (s.mode == "single" or s.local_allowed_in_fog) else (None, None)
    app = App(s, pool, llm=llm, embedder=embedder, pki=PKI(s.pki_dir, s.public_host))
    await app.start()
    servers = await start_grpc(app)
    server = uvicorn.Server(uvicorn.Config(build_api(app), host=s.api_host, port=s.api_port, log_level="warning"))
    logging.getLogger("orchestrator").info(
        "mode=%s api=%s:%s grpc=%s/%s ontology revision %s (%s concepts)",
        s.mode,
        s.api_host,
        s.api_port,
        s.grpc_port,
        s.grpc_enroll_port,
        status["revision"],
        status["indexed"],
    )
    stop = asyncio.Event()
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    except NotImplementedError:  # Windows
        pass
    api_task = asyncio.create_task(server.serve())
    try:
        await asyncio.wait([api_task, asyncio.create_task(stop.wait())], return_when=asyncio.FIRST_COMPLETED)
    finally:
        await app.stop()
        for srv in servers:
            await srv.stop(grace=5)
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
