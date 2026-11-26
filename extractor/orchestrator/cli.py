"""Admin command line: `python -m orchestrator.cli ontology import|index|status`,
`python -m orchestrator.cli quarantine orphans [--older-than-hours 1] [--delete]` and
`python -m orchestrator.cli certificates [--limit 500] [--review]`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from orchestrator.db import create_pool
from orchestrator.settings import Settings


async def _ontology(args, settings: Settings) -> None:
    pool = await create_pool(settings.database_url)
    try:
        if args.action == "import":
            from orchestrator.ontology import import_custom, import_esco

            for path in args.esco:
                started = time.perf_counter()
                report = await import_esco(pool, Path(path))
                print(json.dumps(report | {"seconds": round(time.perf_counter() - started, 1)}))
            for path in args.custom:
                print(json.dumps(await import_custom(pool, Path(path))))
        elif args.action == "index":
            from orchestrator.models import make_embedder
            from orchestrator.ontology import build_index

            # The server's own embedding model (EMBED_BACKEND), kept loaded while indexing.
            embedder = make_embedder(settings, keep_alive="10m")
            started = time.perf_counter()

            def progress(done, total):
                print(f"\r  embedded {done}/{total}", end="", file=sys.stderr, flush=True)

            report = await build_index(pool, embedder, progress=progress)
            print(file=sys.stderr)
            print(json.dumps(report | {"seconds": round(time.perf_counter() - started, 1)}))
        else:
            from orchestrator.ontology import index_status

            print(json.dumps(await index_status(pool, settings.embed_model)))
    finally:
        await pool.close()


async def _quarantine(args, settings: Settings) -> None:
    from orchestrator.blobs import blob_store
    from orchestrator.maintenance import quarantine_orphans, queued_message_count

    pool, blobs = await create_pool(settings.database_url), blob_store(settings)
    try:
        report = await quarantine_orphans(
            pool,
            blobs,
            queued_messages=await queued_message_count(settings),
            older_than_s=args.older_than_hours * 3600,
            delete=args.delete,
        )
        print(json.dumps(report, indent=1))
    finally:
        await pool.close()
        if hasattr(blobs, "close"):
            await blobs.close()


async def _certificates(args, settings: Settings) -> None:
    """The certificates catalogue's run (orchestrator/certificates.py) now: the seed, then every name not settled."""
    from types import SimpleNamespace

    from orchestrator import certificates
    from orchestrator.models import make_embedder, make_llm

    app = SimpleNamespace(
        pool=await create_pool(settings.database_url),
        llm=make_llm(settings),
        embedder=make_embedder(settings, keep_alive="10m"),
    )
    try:
        print(json.dumps(await certificates.run(app, args.limit, auto=not args.review), indent=1))
    finally:
        await app.pool.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m orchestrator.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    onto = sub.add_parser("ontology")
    onto.add_argument("action", choices=["import", "index", "status"])
    onto.add_argument("--esco", nargs="*", default=[])
    onto.add_argument("--custom", nargs="*", default=[])
    quarantine = sub.add_parser("quarantine", help="files in the quarantine container that no job points at")
    quarantine.add_argument("action", choices=["orphans"])
    quarantine.add_argument("--older-than-hours", type=float, default=1.0)
    quarantine.add_argument("--delete", action="store_true", help="delete them (default: only list them)")
    certs = sub.add_parser("certificates", help="the certificates catalogue: the seed, then the names students wrote")
    certs.add_argument("--limit", type=int, default=500, help="names settled in this run")
    certs.add_argument("--review", action="store_true", help="a second model call reviews each new certificate")
    args = parser.parse_args()
    run = {"ontology": _ontology, "quarantine": _quarantine, "certificates": _certificates}[args.command]
    asyncio.run(run(args, Settings()))


if __name__ == "__main__":
    main()
