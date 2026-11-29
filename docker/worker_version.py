"""The laptop worker's version: a fingerprint of exactly the files its image is built from.

    python docker/worker_version.py        prints it (12 hex characters)

CI bakes it into the worker images and the orchestrator (WORKER_VERSION). The orchestrator gives work only to laptops
running the worker it expects, and CI builds a new worker image only when this changes: a push that touches only the
host, the docs or the other pages leaves the laptops' images, and their work, alone.

The fingerprint is git's own hash of each file (git ls-files -s), so it needs a checkout and depends on content only.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# What the laptop's images are built from: the extractor's node image (extractor/node/Dockerfile*: pyproject, core,
# node) with the fog's agent on top (docker/Dockerfile), and the laptop's status page (docker/status-ui.Dockerfile,
# built from ui/ without the other pages).
WORKER_FILES = [
    "extractor/pyproject.toml",
    "extractor/core",
    "extractor/node",
    "docker/Dockerfile",
    "docker/status-ui.Dockerfile",
    "docker/status-ui.nginx.conf",
    "pyfac_fog/__init__.py",
    "pyfac_fog/agent.py",
    "pyfac_fog/control.py",
    "ui",
    ":(exclude)ui/src/admin",
    ":(exclude)ui/src/dashboard",
    ":(exclude)ui/src/join",
    ":(exclude)ui/pages/admin.html",
    ":(exclude)ui/pages/dashboard.html",
    ":(exclude)ui/pages/join.html",
]


def worker_version() -> str:
    listing = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-s", "--", *WORKER_FILES],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if not listing.strip():
        sys.exit("no worker files found: run this in a git checkout of pyfac-fog")
    return hashlib.sha256(listing.encode()).hexdigest()[:12]


if __name__ == "__main__":
    print(worker_version())
