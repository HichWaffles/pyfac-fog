"""Builds the class kit: one zip for classmates' laptops, with what joining needs and extractor/ to build the worker
images from (they aren't public on GHCR).

    python host/pack.py      → host/run/kit/pyfac-fog-class.zip

Inside: this repo's laptop side (join, fog, compose, the worker's status page, extractor/ without its tests and
specs; not host/, harness/, tools/ or tests/). No keys, no certificate, no .env: the certificate and the tokens come
from the host in class (join -Class)."""
from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FOG = HERE.parent
SKIP_TOP = {"host", "harness", "tests", "tools", ".github"}
SKIP_EXTRACTOR = {"tests", "specs", "examples", "scripts"}


def fog_files() -> list[Path]:
    out = subprocess.run(["git", "-C", str(FOG), "ls-files", "--cached", "--others", "--exclude-standard"],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    keep = []
    for f in out:
        parts = f.split("/")
        if not f or parts[0] in SKIP_TOP or (parts[0] == "extractor" and len(parts) > 2 and parts[1] in SKIP_EXTRACTOR):
            continue
        if (FOG / f).is_file():
            keep.append(FOG / f)
    return keep


def add(z: zipfile.ZipFile, path: Path, name: str) -> None:
    info = zipfile.ZipInfo.from_file(path, name)              # forward slashes, whatever the OS
    info.compress_type = zipfile.ZIP_DEFLATED
    mode = 0o755 if name.endswith(".sh") else 0o644           # join.sh and fog.sh stay executable on macOS and Linux
    info.external_attr = (0o100000 | mode) << 16
    z.writestr(info, path.read_bytes())


def main() -> None:
    if not (FOG / "extractor" / "node" / "Dockerfile").exists():
        sys.exit("no extractor/: run python tools/sync_extractor.py first")
    out = HERE / "run" / "kit" / "pyfac-fog-class.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    root = "pyfac-fog"
    with zipfile.ZipFile(out, "w") as z:
        for f in fog_files():
            add(z, f, f"{root}/{f.relative_to(FOG).as_posix()}")
        add(z, HERE / "CLASSMATES.md", f"{root}/CLASSMATES.md")
    names = zipfile.ZipFile(out).namelist()
    secrets = [n for n in names if n.endswith((".env", ".key", ".crt", ".pem")) or "/data/pki" in n]
    if secrets:
        out.unlink()
        sys.exit(f"refused: the kit would contain {secrets}")
    print(f"{out}  ({len(names)} files, {out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
