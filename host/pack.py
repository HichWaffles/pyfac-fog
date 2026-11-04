"""Builds the class kit: one zip for classmates' laptops, with what joining needs and the extractor's source to build
the worker images from (they aren't public on GHCR).

    python host/pack.py [path/to/resume_extractor]      → host/run/kit/pyfac-fog-class.zip

Inside: this repo's laptop side (join, fog, compose, the worker's status page; not host/, harness/ or tests/), and
vendor/resume_extractor with only what the worker images build from (pyproject.toml, core/, node/). No keys, no
certificate, no .env: the certificate and the tokens come from the host in class (join -Class)."""
from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FOG = HERE.parent
SKIP_TOP = {"host", "harness", "tests", ".github"}
VENDOR = ["pyproject.toml", ".dockerignore", "core", "node"]
VENDOR_SKIP = {"__pycache__", ".env", "config", ".pytest_cache"}


def fog_files() -> list[Path]:
    out = subprocess.run(["git", "-C", str(FOG), "ls-files", "--cached", "--others", "--exclude-standard"],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    return [FOG / f for f in out if f and f.split("/")[0] not in SKIP_TOP and (FOG / f).is_file()]


def vendor_files(extractor: Path) -> list[Path]:
    files = []
    for entry in VENDOR:
        path = extractor / entry
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files += [p for p in path.rglob("*") if p.is_file() and not (set(p.relative_to(extractor).parts) & VENDOR_SKIP)
                      and p.suffix not in (".pyc",)]
    return files


def add(z: zipfile.ZipFile, path: Path, name: str) -> None:
    info = zipfile.ZipInfo.from_file(path, name)              # forward slashes, whatever the OS
    info.compress_type = zipfile.ZIP_DEFLATED
    mode = 0o755 if name.endswith(".sh") else 0o644           # join.sh and fog.sh stay executable on macOS and Linux
    info.external_attr = (0o100000 | mode) << 16
    z.writestr(info, path.read_bytes())


def main() -> None:
    extractor = Path(sys.argv[1]) if len(sys.argv) > 1 else FOG.parent / "pyfac-12" / "resume_extractor"
    if not (extractor / "node" / "Dockerfile").exists():
        sys.exit(f"no resume_extractor at {extractor} (pass its path)")
    out = HERE / "run" / "kit" / "pyfac-fog-class.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    root = "pyfac-fog"
    with zipfile.ZipFile(out, "w") as z:
        for f in fog_files():
            add(z, f, f"{root}/{f.relative_to(FOG).as_posix()}")
        for f in vendor_files(extractor):
            add(z, f, f"{root}/vendor/resume_extractor/{f.relative_to(extractor).as_posix()}")
        add(z, HERE / "CLASSMATES.md", f"{root}/CLASSMATES.md")
    names = zipfile.ZipFile(out).namelist()
    secrets = [n for n in names if n.endswith((".env", ".key", ".crt", ".pem")) or "/data/pki" in n]
    if secrets:
        out.unlink()
        sys.exit(f"refused: the kit would contain {secrets}")
    print(f"{out}  ({len(names)} files, {out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
