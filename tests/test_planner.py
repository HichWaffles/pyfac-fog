"""The fog's planner (pyfac_fog/planner.py) over the extractor's, without a database: the decisions it changes, and
that what it relies on in extractor/ is still there after a sync."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from orchestrator import pipeline as p
from orchestrator import runtime
from orchestrator.store import NewTask
from pyfac_fog import planner

EXAMPLES = Path(__file__).resolve().parents[1] / "extractor" / "examples"
JOB = {"id": "00000000-0000-0000-0000-000000000001", "profile": "staged"}


def t(type_, status="succeeded"):
    return {"type": type_, "status": status}


@pytest.fixture
def fog(monkeypatch):
    """The fog's planner over a stand-in for the extractor's: it answers what each test says."""
    answer = {"decision": None}

    async def base(app, conn, job, tasks):
        return answer["decision"]

    profile = json.loads(next(EXAMPLES.glob("*.profile.json")).read_text(encoding="utf-8"))

    async def outputs(conn, job_id, type_=None, prefix=None):
        return [{"output": {"profile": profile}, "status": "succeeded"}]

    monkeypatch.setattr(p, "plan", base)
    monkeypatch.setattr(p, "outputs", outputs)
    monkeypatch.delitem(runtime.INTERNAL, "merge", raising=False)
    assert planner.install()
    yield answer
    planner.uninstall()


def merge_task():
    return NewTask("m", "merge", "finalize", "compute", {"big": "input"}, requirements={"pii": True})


async def test_the_merge_runs_on_the_host(fog):
    fog["decision"] = [merge_task()]
    (task,) = await p.plan(None, None, JOB, [t("extract.experience")])
    assert (task.type, task.kind, task.input, task.requirements) == ("merge", "internal", {}, {})
    assert runtime.INTERNAL["merge"] is planner.run_merge


async def test_cleanup_starts_beside_linking_as_soon_as_the_merge_is_done(fog):
    fog["decision"] = [NewTask("lp", "link_prepare", "finalize", "internal", {})]
    new = await p.plan(None, None, JOB, [t("merge")])
    assert [x.type for x in new] == ["link_prepare", "cleanup"]
    assert new[1].kind == "llm"
    fog["decision"] = None                                   # later: nothing new from the extractor's planner
    assert await p.plan(None, None, JOB, [t("merge"), t("cleanup", "running")]) is None, "never a second cleanup"


async def test_its_input_is_what_the_late_cleanup_would_have_had(fog):
    """Same contact and school fields from the merge as from finalize_skills (the stand-in returns one profile for
    both, as finalize_skills leaves the metadata alone)."""
    assert await planner.early_cleanup_task(None, JOB) == await p.cleanup_task(None, JOB)


async def test_persist_waits_for_the_skills_to_be_placed(fog):
    fog["decision"] = [NewTask("ps", "persist", "finalize", "internal", {})]
    running = [t("merge"), t("cleanup"), t("embed.profile"), t("place", "running")]
    assert await p.plan(None, None, JOB, running) is None
    placed = running[:-1] + [t("place")]
    assert [x.type for x in await p.plan(None, None, JOB, placed)] == ["persist"]


async def test_relinks_offers_and_failures_go_through_untouched(fog):
    fog["decision"] = [merge_task()]
    for profile in ("relink", "offers"):
        (task,) = await p.plan(None, None, {**JOB, "profile": profile}, [t("merge")])
        assert task.kind == "compute"
    fog["decision"] = p.Fail("extraction_failed", "x")
    assert await p.plan(None, None, JOB, [t("merge")]) is fog["decision"]


def test_install_is_idempotent_and_reversible(monkeypatch):
    original = p.plan
    assert planner.install() and not planner.install()
    assert planner.uninstall() and not planner.uninstall()
    assert p.plan is original and "merge" not in runtime.INTERNAL
