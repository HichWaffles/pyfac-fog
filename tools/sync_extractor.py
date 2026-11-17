"""Copies resume_extractor from pyfac-12 into extractor/, so pyfac-fog runs on its own: the orchestrator (the pipeline,
the scheduler and its scoring, the gRPC gateway, migrations), the task handlers laptops run (core/), the node agent,
the recruiting service (retrieval/), the protocol, the specs and the tests.

    python tools/sync_extractor.py [path/to/pyfac-12/resume_extractor]

extractor/ is a snapshot, not a fork: pyfac-12 is only read (never changed for the fog), and only as of its last
commit, never its working tree (tools/committed.py). SNAPSHOT.md records the commit. Never copied: data_api/,
eval/ (real CVs), bench/, keys or .env files."""
from __future__ import annotations

import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from committed import committed  # noqa: E402

FOG = Path(__file__).resolve().parent.parent
DEST = FOG / "extractor"
TOP = {"core", "orchestrator", "node", "proto", "retrieval", "scripts", "specs", "examples", "tests", "data"}
ROOT_FILES = {"pyproject.toml", "README.md", "docker-compose.yml", "docker-compose.dev.yml", ".env.example",
              ".dockerignore", ".gitattributes"}
NEVER = re.compile(r"(^|/)(eval|bench|data_api|pki|blobs)(/|$)|(^|/)\.env$|\.(key|pem|p12)$")
LEFT_OUT = re.compile(r"^\s*(from|import)\s+(data_api|bench)\b", re.M)
TEST_IMPORT = re.compile(r"^\s*from\s+tests\.(\w+)\s+import", re.M)


def wanted(rel: str) -> bool:
    top = rel.split("/")[0]
    if NEVER.search(rel) or (top not in TOP and rel not in ROOT_FILES):
        return False
    if top == "data":
        return rel.startswith("data/ontology/") and not rel.endswith(".zip")
    return True


def without_left_out_tests(files: dict[str, bytes]) -> dict[str, bytes]:
    """Drops the tests that import what's left out (bench, the data API), and then the tests that import those
    tests' helpers, until nothing changes."""
    tests = {Path(f).stem: f for f in files if f.startswith("tests/") and f.endswith(".py")}
    text = {name: files[f].decode("utf-8", errors="replace") for name, f in tests.items()}
    dropped = {name for name, t in text.items() if LEFT_OUT.search(t)}
    while True:
        more = {name for name, t in text.items() if name not in dropped and set(TEST_IMPORT.findall(t)) & dropped}
        if not more:
            break
        dropped |= more
    return {f: b for f, b in files.items() if not (f in tests.values() and Path(f).stem in dropped)}


def main() -> None:
    src = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else FOG.parent / "pyfac-12" / "resume_extractor"
    if not (src / "orchestrator" / "pipeline.py").exists():
        sys.exit(f"no resume_extractor at {src}")
    everything, commit, dirty = committed(src)
    files = without_left_out_tests({f: b for f, b in everything.items() if wanted(f)})
    if DEST.exists():
        shutil.rmtree(DEST)
    for f, content in files.items():
        (DEST / f).parent.mkdir(parents=True, exist_ok=True)
        (DEST / f).write_bytes(content)
    skipped = sorted(f for f in everything if f.startswith("tests/") and f.endswith(".py") and f not in files)
    (DEST / "SNAPSHOT.md").write_text(
        "# extractor/: a snapshot of pyfac-12's resume_extractor\n\n"
        "Don't edit it here, and pyfac-12 isn't changed for the fog: layers in pyfac_fog/ change what the fog needs.\n"
        "Refresh with `python tools/sync_extractor.py` (copies pyfac-12's last commit, never its working tree).\n\n"
        f"- Commit: `{commit}`\n"
        f"- Synced: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, {len(files)} files\n"
        f"- Not copied: {len(dirty)} uncommitted change(s) in pyfac-12 at the time" + (f" ({', '.join(dirty)})" if dirty else "") + "\n"
        "- Left out: eval/ (real CVs), bench/, the data API (data_api/) and the tests that need them"
        f" ({', '.join(Path(s).name for s in skipped) or 'none'}), the ESCO zips (data/ontology/esco, 19 MB:"
        " only needed to build the index from scratch), keys and .env files.\n", encoding="utf-8")
    print(f"extractor/ from {src} @ {commit}: {len(files)} files"
          + (f" ({len(dirty)} uncommitted change(s) in pyfac-12 left out)" if dirty else ""))


if __name__ == "__main__":
    main()
