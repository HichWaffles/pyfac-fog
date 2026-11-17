"""pyfac-12's files as of its last commit (HEAD), read with git archive: the syncs copy only committed code, never
the working tree, where another session's unfinished change may sit (2026-11-17: an uncommitted migration that
turned laptop nodes off nearly came along)."""
from __future__ import annotations

import io
import subprocess
import tarfile
from pathlib import Path


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def committed(directory: Path) -> tuple[dict[str, bytes], str, list[str]]:
    """{path relative to `directory`: content} at HEAD, the short commit, and the paths that differ in the working
    tree (left out: reported, never copied)."""
    top = git(directory, "rev-parse", "--show-toplevel").strip()
    prefix = git(directory, "rev-parse", "--show-prefix").strip().rstrip("/")
    tree = f"HEAD:{prefix}" if prefix else "HEAD"
    # From the top of the repository: run inside a subdirectory, `git archive HEAD:<prefix>` gives an empty tree.
    raw = subprocess.run(["git", "-C", top, "archive", "--format=tar", tree], capture_output=True, check=True).stdout
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        for member in tar.getmembers():
            if member.isfile():
                files[member.name] = tar.extractfile(member).read()
    commit = git(directory, "rev-parse", "--short", "HEAD").strip()
    dirty = [line[3:] for line in git(directory, "status", "--porcelain", "--", ".").splitlines()]
    return files, commit, dirty
