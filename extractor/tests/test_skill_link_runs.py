"""Skill-links runs the extractor starts itself at a CV upload (orchestrator/skill_links.py, migration 0023): when many
CVs came in since the last run, or more than a week went by."""
from __future__ import annotations

import asyncio
import datetime as dt
from types import SimpleNamespace

from orchestrator import broader, certificates, groups, implies, skill_links
from tests.test_orchestrator_flow import app  # noqa: F401  (fresh test DB, migrations applied)
from tests.test_retrieval import add_student, profile, unit

NOW = dt.datetime(2026, 10, 27, tzinfo=dt.timezone.utc)
SETTINGS = SimpleNamespace(skill_links_auto_min_cvs=20, skill_links_auto_share=0.10, skill_links_auto_days=7.0)


def state(cvs=0, profiles=100, days=1.0, running=0) -> dict:
    return {"cvs": cvs, "profiles": profiles, "at": NOW - dt.timedelta(days=days), "running": running}


def test_a_run_is_due_after_many_cvs_or_more_than_a_week():
    assert skill_links.due(state(cvs=19), SETTINGS, NOW) is None                 # under the minimum
    assert skill_links.due(state(cvs=20), SETTINGS, NOW) == "cvs"
    assert skill_links.due(state(cvs=30, profiles=500), SETTINGS, NOW) is None   # under 10 % of 500
    assert skill_links.due(state(cvs=50, profiles=500), SETTINGS, NOW) == "cvs"
    assert skill_links.due(state(days=7.0), SETTINGS, NOW) is None               # more than a week, not a week
    assert skill_links.due(state(days=7.1), SETTINGS, NOW) == "week"
    assert skill_links.due(state(cvs=99, days=30, running=1), SETTINGS, NOW) is None   # one at a time


async def test_an_upload_starts_a_run_when_due_and_counting_starts_again(app, monkeypatch):
    calls: list[str] = []

    def step(name):
        async def run(app, limit, *, auto):
            calls.append(name)
            return {"asked": 0}
        return run

    for module in (groups, broader, implies, certificates):
        monkeypatch.setattr(module, "run", step(module.__name__.split(".")[-1]))
    monkeypatch.setattr(app.settings, "skill_links_auto_min_cvs", 2)
    app.llm = object()
    # The migration's baseline: nothing due on deploy.
    assert await skill_links.check(app) is None
    await add_student(app, "google:a", profile("Ann Lee", skills=["React"]), unit(1))
    assert await skill_links.check(app) is None                                 # one CV: not enough
    await add_student(app, "google:b", profile("Bob Ray", skills=["Flutter"]), unit(1))

    skill_links.on_upload(app)                                                   # in the background
    await asyncio.gather(*app._skill_links_checks)
    await app.skill_links_run
    assert calls == ["groups", "broader", "implies", "certificates"]
    run = await app.pool.fetchrow("SELECT * FROM skill_link_runs ORDER BY id DESC LIMIT 1")
    assert run["trigger"] == "auto:cvs" and run["cvs"] == 2 and run["finished_at"] is not None
    assert set(run["result"]) == {"groups", "broader", "implies", "certificates"}
    assert await skill_links.check(app) is None                                  # counted from this run on

    # An offer uploaded over HTTP is no CV: nothing checked.
    skill_links.on_upload(app, "offers")
    assert not app._skill_links_checks

    # More than a week later, the next upload starts one whatever the count.
    await app.pool.execute("UPDATE skill_link_runs SET started_at = started_at - interval '8 days'")
    await app.pool.execute("UPDATE jobs SET created_at = created_at - interval '8 days'")
    assert await skill_links.check(app) == "week"
    await app.skill_links_run


async def test_a_run_going_on_elsewhere_blocks_another(app, monkeypatch):
    monkeypatch.setattr(app.settings, "skill_links_auto_days", 0)
    app.llm = object()
    await app.pool.execute("INSERT INTO skill_link_runs(trigger) VALUES ('admin')")      # unfinished, recent
    assert await skill_links.check(app) is None
    # Started too long ago, it died with its process: a new one may start.
    await app.pool.execute("UPDATE skill_link_runs SET started_at = now() - interval '7 hours' WHERE finished_at IS NULL")
    for module in (groups, broader, implies, certificates):
        monkeypatch.setattr(module, "run", lambda app, limit, *, auto: asyncio.sleep(0, {}))
    assert await skill_links.check(app) == "week"
    await app.skill_links_run
