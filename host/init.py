"""The class host's one-shot setup, run in the orchestrator's image before the orchestrator starts (host/compose.yml,
service `init`): the database schema, the skill ontology and its index. Idempotent: on later starts it sees the index
ready and exits at once.

The class database is its own Postgres (a volume of this compose project): it never holds the dev database's real CVs.
The index is built with the embedding model the laptops run, served once by the ollama-embed container. Without the
ESCO zips (mount them at /app/data/ontology/esco, see extractor/data/ontology/README.md) only the IT vocabulary is
imported: every step of a CV still runs, tech skills get linked, other skills stay as written."""
from __future__ import annotations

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
    req = urllib.request.Request(OLLAMA + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def main() -> None:
    s = status()
    if s["ready"]:
        say(f"Skill index ready: revision {s['revision']}, {s['indexed']} skills")
        return
    say(f"Skill index not ready yet ({s}): building it")
    for _ in range(60):                                     # ollama-embed starting
        try:
            ollama("/api/version", timeout=3)
            break
        except OSError:
            time.sleep(2)
    say(f"Getting {MODEL} into the host's embedding server (about 0.6 GB, once)")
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
