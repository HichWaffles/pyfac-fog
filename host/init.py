"""The class host's one-shot setup, run in the orchestrator's image before the orchestrator starts (host/compose.yml,
service `init`): the database schema, the skill ontology and its index. Idempotent: on later starts it sees the index
ready and exits at once.

The class database is its own Postgres (a volume of this compose project): it never holds the dev database's real CVs.
The host runs no model, so the index is not built here when it can be had otherwise:

1. Copied from the dev database (SEED_DATABASE_URL, by default resume_extractor's dev Postgres on this laptop, port
   55432): only the ontology tables (concepts, labels, relations, their vectors, skill groups and links, the
   certificates catalogue). No CV, no person. It must have been indexed with the laptops' model (EMBED_MODEL).
2. Otherwise built through an Ollama serving EMBED_MODEL: another machine (host.ps1 -IndexOllama http://<it>:11434), or
   this one only when asked (host.ps1 -LocalIndex starts the ollama-embed container). Without the ESCO zips (mount
   them at /app/data/ontology/esco, see extractor/data/ontology/README.md) only the IT vocabulary is imported: every
   step of a CV still runs, tech skills get linked, other skills stay as written."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

OLLAMA = os.environ.get("OLLAMA_URL", "http://ollama-embed:11434")
MODEL = os.environ.get("EMBED_MODEL", "qwen3-embedding:0.6b")
DIGEST = os.environ.get("EMBED_DIGEST", "")
ESCO = Path("/app/data/ontology/esco")
CUSTOM = "/app/data/ontology/it_skills.json"
SEED = os.environ.get("SEED_DATABASE_URL", "")
TARGET = os.environ.get("DATABASE_URL", "")
# The ontology and what was learnt about it, in the order their foreign keys need. Nothing about a CV or a person.
ONTOLOGY = [
    "ontology_sources",
    "ontology_revisions",
    "concepts",
    "concept_labels",
    "alias_bindings",
    "concept_relations",
    "concept_embeddings",
    "skill_groups",
    "group_members",
    "broader_proposals",
    "implies_proposals",
    "tool_proposals",
    "certificates",
    "certificate_skills",
]
SCHEMA = "resume_extractor"


def say(text: str) -> None:
    print(f"==> {text}", flush=True)


def cli(*args: str) -> str:
    r = subprocess.run([sys.executable, "-m", "orchestrator.cli", *args], capture_output=True, text=True)
    sys.stderr.write(r.stderr[-4000:])
    if r.returncode:
        sys.exit(f"orchestrator.cli {' '.join(args)} failed ({r.returncode})")
    return r.stdout


def status() -> dict:
    # The CLI applies the migrations first, so this also creates the schema on a new database.
    lines = [line for line in cli("ontology", "status").splitlines() if line.startswith("{")]
    return json.loads(lines[-1])


def ollama(path: str, body: dict | None = None, timeout: float = 30) -> dict:
    req = urllib.request.Request(
        OLLAMA + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


async def _columns(conn, table: str) -> list[str]:
    return [
        r[0]
        for r in await conn.fetch(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = $1 AND table_name = $2 "
            "ORDER BY ordinal_position",
            SCHEMA,
            table,
        )
    ]


SEQUENCES = (
    "SELECT s.relname, t.relname, a.attname FROM pg_class s "
    "JOIN pg_depend d ON d.objid = s.oid JOIN pg_class t ON t.oid = d.refobjid "
    "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid "
    "JOIN pg_namespace n ON n.oid = t.relnamespace "
    "WHERE s.relkind = 'S' AND n.nspname = $1 AND t.relname = ANY($2::text[])"
)


async def copy_ontology() -> int:
    """The ontology tables from the seed database into ours, in one transaction (binary COPY: the vectors as they
    are). Returns how many skills the seed had indexed with MODEL; 0 when it has none (then nothing is copied)."""
    import asyncpg

    src = await asyncpg.connect(SEED, timeout=5)
    try:
        indexed = await src.fetchval(f"SELECT count(*) FROM {SCHEMA}.concept_embeddings WHERE model = $1", MODEL)
        if not indexed:
            return 0
        dst = await asyncpg.connect(TARGET)
        try:
            async with dst.transaction():
                await dst.execute("TRUNCATE " + ", ".join(f"{SCHEMA}.{t}" for t in ONTOLOGY) + " CASCADE")
                for table in ONTOLOGY:
                    theirs = set(await _columns(src, table))
                    columns = [c for c in await _columns(dst, table) if c in theirs]
                    if not columns:
                        continue  # a table the seed's older schema doesn't have
                    buf = io.BytesIO()
                    await src.copy_from_table(table, schema_name=SCHEMA, columns=columns, output=buf, format="binary")
                    buf.seek(0)
                    await dst.copy_to_table(table, schema_name=SCHEMA, columns=columns, source=buf, format="binary")
                # The ids came with the rows: the sequences behind them go on after the copied ones.
                for seq, table, column in await dst.fetch(SEQUENCES, SCHEMA, ONTOLOGY):
                    top = await dst.fetchval(f"SELECT max({column}) FROM {SCHEMA}.{table}")
                    await dst.execute("SELECT setval($1, $2, $3)", f"{SCHEMA}.{seq}", top or 1, top is not None)
        finally:
            await dst.close()
        return indexed
    finally:
        await src.close()


def ollama_up(seconds: float) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            ollama("/api/version", timeout=3)
            return True
        except OSError:
            time.sleep(2)
    return False


def main() -> None:
    s = status()
    if s["ready"]:
        say(f"Skill index ready: revision {s['revision']}, {s['indexed']} skills")
        return
    copied = 0
    if SEED:
        say("Skill index not ready yet: copying it from the dev database (the ontology tables only, no CV)")
        try:
            copied = asyncio.run(copy_ontology())
        except Exception as exc:  # no dev database here, or one without the schema
            say(f"Nothing copied from the dev database ({type(exc).__name__}: {str(exc)[:160]})")
        if copied:
            s = status()
            if s["ready"]:
                say(f"Skill index ready: revision {s['revision']}, {s['indexed']} skills (copied)")
                return
            say(f"Copied, but the index still isn't complete ({s}): building the rest")
    if not ollama_up(20):
        sys.exit(
            f"The skill index can't be made: no dev database to copy it from, and no Ollama at {OLLAMA}.\n"
            "Start the dev Postgres that has it (docker start resume_extractor-postgres-1), or build it through\n"
            "another machine's Ollama (host.ps1 -IndexOllama http://<machine>:11434), or on this one\n"
            "(host.ps1 -LocalIndex: downloads Ollama, about 3 GB, and the model, 0.6 GB)."
        )
    say(f"Building the skill index through {OLLAMA}")
    say(f"Getting {MODEL} into that embedding server (about 0.6 GB, once)")
    ollama("/api/pull", {"model": MODEL, "stream": False}, timeout=1800)
    held = {m["name"]: m["digest"] for m in ollama("/api/tags").get("models", [])}
    digest = held.get(MODEL) or held.get(MODEL + ":latest", "")
    if DIGEST and not digest.startswith(DIGEST):
        sys.exit(f"{MODEL} here is build {digest[:12]}, not {DIGEST}: the laptops' vectors wouldn't match the index")
    if not s["revision"]:
        zips = sorted(str(p) for p in ESCO.glob("*.zip"))
        if zips:
            say(f"Importing ESCO ({len(zips)} files) and the IT vocabulary")
            print(cli("ontology", "import", "--esco", *zips, "--custom", CUSTOM), flush=True)
        else:
            say("No ESCO zips: importing the IT vocabulary only (tech skills get linked, other skills stay as written)")
            print(cli("ontology", "import", "--custom", CUSTOM), flush=True)
    say("Building the index (minutes with ESCO, seconds without)")
    print(cli("ontology", "index"), flush=True)
    s = status()
    if not s["ready"]:
        sys.exit(f"The index still isn't ready: {s}")
    say(f"Skill index ready: revision {s['revision']}, {s['indexed']} skills")


if __name__ == "__main__":
    main()
