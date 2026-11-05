"""Copies resume_extractor from pyfac-12 into extractor/, so pyfac-fog runs on its own: the orchestrator (the pipeline,
the scheduler and its scoring, the gRPC gateway, migrations), the task handlers laptops run (core/), the node agent,
the protocol, the specs and the tests.

    python tools/sync_extractor.py [path/to/pyfac-12/resume_extractor]

extractor/ is a snapshot, not a fork: change the code in pyfac-12 and sync again. SNAPSHOT.md records the commit
it came from. Only files git tracks are copied, never the recruiting services (retrieval/, data_api/ and their
tests), eval/ (real CVs), bench/, keys or .env files."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

FOG = Path(__file__).resolve().parent.parent
DEST = FOG / "extractor"
TOP = {"core", "orchestrator", "node", "proto", "scripts", "specs", "examples", "tests", "data"}
ROOT_FILES = {"pyproject.toml", "README.md", "docker-compose.yml", "docker-compose.dev.yml", ".env.example",
              ".dockerignore", ".gitattributes"}
NEVER = re.compile(r"(^|/)(eval|bench|retrieval|data_api|pki|blobs)(/|$)|(^|/)\.env$|\.(key|pem|p12)$")
LEFT_OUT = re.compile(r"^\s*(from|import)\s+(retrieval|data_api|bench)\b", re.M)
TEST_IMPORT = re.compile(r"^\s*from\s+tests\.(\w+)\s+import", re.M)


def git(src: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(src), *args], capture_output=True, text=True, check=True).stdout


def wanted(rel: str) -> bool:
    top = rel.split("/")[0]
    if NEVER.search(rel) or (top not in TOP and rel not in ROOT_FILES):
        return False
    if top == "data":
        return rel.startswith("data/ontology/") and not rel.endswith(".zip")
    return True


def without_left_out_tests(src: Path, files: list[str]) -> list[str]:
    """Drops the tests that import what's left out (bench, the recruiting services), and then the tests that import
    those tests' helpers, until nothing changes."""
    tests = {Path(f).stem: f for f in files if f.startswith("tests/") and f.endswith(".py")}
    text = {name: (src / f).read_text(encoding="utf-8", errors="replace") for name, f in tests.items()}
    dropped = {name for name, t in text.items() if LEFT_OUT.search(t)}
    while True:
        more = {name for name, t in text.items() if name not in dropped and set(TEST_IMPORT.findall(t)) & dropped}
        if not more:
            break
        dropped |= more
    return [f for f in files if not (f in tests.values() and Path(f).stem in dropped)]


def main() -> None:
    src = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else FOG.parent / "pyfac-12" / "resume_extractor"
    if not (src / "orchestrator" / "pipeline.py").exists():
        sys.exit(f"no resume_extractor at {src}")
    files = without_left_out_tests(src, [f for f in git(src, "ls-files").splitlines()
                                         if f and (src / f).is_file() and wanted(f)])
    commit = git(src, "rev-parse", "--short", "HEAD").strip()
    dirty = [line[3:] for line in git(src, "status", "--porcelain", "--", *TOP, *ROOT_FILES).splitlines()]
    if DEST.exists():
        shutil.rmtree(DEST)
    for f in files:
        (DEST / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / f, DEST / f)
    skipped = sorted(f for f in git(src, "ls-files", "tests").splitlines() if f.endswith(".py") and f not in files)
    (DEST / "SNAPSHOT.md").write_text(
        "# extractor/: a snapshot of pyfac-12's resume_extractor\n\n"
        "Don't edit it here: change pyfac-12, then `python tools/sync_extractor.py`.\n\n"
        f"- Commit: `{commit}`{' plus uncommitted changes in ' + ', '.join(dirty) if dirty else ''}\n"
        f"- Synced: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, {len(files)} files\n"
        "- Left out: eval/ (real CVs), bench/, the recruiting services (retrieval/, data_api/) and their tests"
        f" ({', '.join(Path(s).name for s in skipped) or 'none'}), the ESCO zips (data/ontology/esco, 19 MB:"
        " only needed to build the index from scratch), keys and .env files.\n", encoding="utf-8")
    print(f"extractor/ from {src} @ {commit}{' (+ uncommitted changes)' if dirty else ''}: {len(files)} files")


if __name__ == "__main__":
    main()
