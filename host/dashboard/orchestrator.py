"""Calls to the orchestrator's API, and the list of CVs sent from the dashboard (a JSON file)."""

from __future__ import annotations

import json
import threading
import time

import httpx

from host.dashboard import classdb
from host.dashboard.settings import CONFIG

# One client for every call: a new one costs seconds on Windows (TLS setup, proxy lookup). X-Caller names the
# dashboard in the orchestrator's request log.
_client = httpx.Client(timeout=20, trust_env=False, headers={"X-Caller": "dashboard"})
_jobs_lock = threading.Lock()


def api(method: str, path: str, **kw) -> httpx.Response:
    headers = {"Authorization": f"Bearer {CONFIG['key']}"} if CONFIG["key"] else {}
    return _client.request(method, CONFIG["api"] + path, headers=headers, **kw)


_fleet: dict = {"at": float("-inf"), "answer": None}


def fleet_version(max_age_s: float = 5) -> dict | None:
    """The worker version (and release) the orchestrator expects, asked at most every few seconds: every laptop's
    updater polls it. None when the orchestrator doesn't answer."""
    if time.monotonic() - _fleet["at"] >= max_age_s:
        try:
            ready = api("GET", "/readyz").json()
            answer = {"worker_version": ready.get("worker_version"), "release": ready.get("release")}
        except (httpx.HTTPError, ValueError):
            answer = None
        _fleet.update(at=time.monotonic(), answer=answer)
    return _fleet["answer"]


def enroll_token(display_name: str, ttl_s: int = 3600) -> str:
    form = {"display_name": display_name, "trust_tier": "trusted", "region": "class", "ttl_s": str(ttl_s)}
    r = api("POST", "/admin/enrollment-tokens", data=form)
    r.raise_for_status()
    return r.json()["token"]


# CVs sent from the dashboard


def load_jobs() -> list[dict]:
    try:
        return json.loads(CONFIG["jobs"].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save_jobs(jobs: list[dict]) -> None:
    CONFIG["jobs"].parent.mkdir(parents=True, exist_ok=True)
    CONFIG["jobs"].write_text(json.dumps(jobs, indent=1), encoding="utf-8")


def file_names() -> dict[str, str | None]:
    return {j["id"]: j.get("file") for j in load_jobs()}


def submit(filename: str, data: bytes) -> dict:
    r = api("POST", "/v1/jobs", files={"file": (filename, data)}, data={"profile": "staged", "source": "api"})
    if r.status_code != 202:
        raise ValueError(r.json().get("detail") or r.text)
    job = {"id": r.json()["job_id"], "file": filename, "sent_at": time.time(), "status": "queued"}
    with _jobs_lock:
        _save_jobs([*load_jobs(), job])
    return job


def summarize(job_id: str) -> dict | None:
    """A few lines of a finished profile for the class page."""
    try:
        r = api("GET", f"/v1/jobs/{job_id}/result")
        if r.status_code != 200:
            return None
        p = r.json()
    except (httpx.HTTPError, ValueError):
        return None

    def joined(*parts: str | None) -> str:
        return " · ".join(x for x in parts if x)

    skills = [{"name": s.get("name"), "linked": s.get("link_status") == "resolved"} for s in p.get("skills") or []]
    experience = [joined(e.get("title"), e.get("company")) for e in p.get("experiences") or []]
    education = [joined(e.get("degree"), e.get("institution")) for e in p.get("education") or []]
    return {
        "skills": [s for s in skills if s["name"]][:40],
        "experience": [e for e in experience if e][:6],
        "education": [e for e in education if e][:4],
        "summary": ((p.get("summaries") or {}).get("profile") or "")[:500],
    }


def _refresh(job: dict, names: dict[str, str]) -> dict:
    """The job's latest state from the orchestrator; a finished job is marked final and not asked again."""
    try:
        s = api("GET", f"/v1/jobs/{job['id']}").json()
    except (httpx.HTTPError, ValueError):
        return job
    steps = [
        {
            "type": t["type"],
            "status": t["status"],
            "laptop": names.get(t["node"], t["node"]) if t["node"] else ("host" if t["executor"] else None),
            "ms": t["ms"],
        }
        for t in s.get("tasks", [])
    ]
    job.update(
        status=s["status"],
        phase=s.get("phase"),
        error=s.get("error"),
        steps=steps,
        started_at=str(s.get("started_at") or ""),
        completed_at=str(s.get("completed_at") or ""),
    )
    if s["status"] in ("completed", "failed", "cancelled"):
        job["final"] = True
        if s["status"] == "completed":
            job["summary"] = summarize(job["id"])
    return job


# What the pages show


def _public() -> dict:
    return {
        "code": "" if CONFIG["invites_only"] else CONFIG["code"],
        "invites_only": CONFIG["invites_only"],
        "host_ip": CONFIG["host_ip"],
    }


def class_state() -> dict:
    """Everything the class page shows: the laptops and the last 30 CVs sent."""
    out: dict = _public() | {
        "port": CONFIG["port"],
        "release": CONFIG["release"],
        "nodes": [],
        "jobs": [],
        "orchestrator": None,
    }
    try:
        out["orchestrator"] = api("GET", "/readyz").json()
        out["nodes"] = api("GET", "/admin/nodes").json()
    except (httpx.HTTPError, ValueError) as exc:
        out["error"] = f"the orchestrator doesn't answer ({type(exc).__name__})"
        return out
    names = {n["id"][:8]: n.get("name") or n["id"][:8] for n in out["nodes"]}
    out["jobs"] = [job if job.get("final") else _refresh(job, names) for job in load_jobs()[-30:]]
    with _jobs_lock:
        merged = {j["id"]: j for j in load_jobs()} | {j["id"]: j for j in out["jobs"]}
        _save_jobs(list(merged.values()))
    out["jobs"].reverse()
    return out


def admin_state() -> dict:
    """Everything the orchestrator view shows. A part that fails is listed in `errors`; the rest still shows."""
    out: dict = {}
    errors: list[str] = []
    for key, path in (
        ("overview", "/admin/overview"),
        ("nodes", "/admin/nodes"),
        ("decisions", "/admin/decisions?limit=40"),
    ):
        try:
            r = api("GET", path)
            r.raise_for_status()
            out[key] = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            errors.append(f"{path}: {type(exc).__name__}")
    try:
        out["jobs"] = classdb.recent_jobs(file_names())
    except Exception as exc:  # the database is down or not configured
        errors.append(f"jobs: {type(exc).__name__}: {str(exc)[:200]}")
    names = {n["id"]: n.get("name") for n in out.get("nodes", [])}
    for d in out.get("decisions", []):
        d["chosen_name"] = names.get(d.get("chosen"), (d.get("chosen") or "")[:8])
        for r in d.get("ranked", []):
            r["name"] = names.get(r.get("node"), (r.get("node") or "")[:8])
    if errors:
        out["errors"] = errors
    return out | _public()
