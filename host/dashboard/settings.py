"""Configuration, read once from the environment. Tests change entries in CONFIG directly."""

from __future__ import annotations

import os
import re
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent
RUN = HOST / "run"

CONFIG = {
    "api": os.environ.get("API_URL", "http://127.0.0.1:8080"),
    "key": os.environ.get("API_KEY", ""),
    "db": os.environ.get("CLASS_DB", ""),  # read-only, for the job graph
    "code": os.environ.get("CLASS_CODE", ""),
    "invites_only": bool(os.environ.get("INVITES_ONLY")),
    "auth_secret": os.environ.get("FOG_AUTH_SECRET", ""),  # empty: nobody can sign in to the apps
    "host_ip": os.environ.get("HOST_IP", "127.0.0.1"),
    "tls_name": os.environ.get("TLS_NAME", "pyfac-class"),
    "session_port": os.environ.get("SESSION_PORT", "8443"),
    "enroll_port": os.environ.get("ENROLL_PORT", "8444"),
    "port": int(os.environ.get("DASHBOARD_PORT", "7900")),
    # In Docker, every client looks remote, so the ports do the separating: the class network reaches only
    # PUBLIC_PORT (the join desk); DASHBOARD_PORT is published on the laptop's 127.0.0.1. Without PUBLIC_PORT there is
    # one port, and the dashboard answers 127.0.0.1 only.
    "public_port": int(os.environ.get("PUBLIC_PORT") or 0),
    "ca": Path(os.environ.get("CA_PATH", RUN / "data" / "pki" / "ca.crt")),
    "jobs": Path(os.environ.get("JOBS_FILE", RUN / "jobs.json")),
    "samples": Path(os.environ.get("SAMPLES_DIR", HOST / "samples")),
    "ui": Path(os.environ.get("UI_DIR", HOST.parent / "ui" / "dist")),
    "kit": Path(os.environ.get("KIT", RUN / "kit" / "pyfac-fog-class.zip")),
    "release": os.environ.get("FOG_BUILD") or None,
}

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,40}$")  # a laptop's or a person's name
MAX_UPLOAD = 8 * 1024 * 1024
