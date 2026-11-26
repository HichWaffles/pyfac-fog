"""The fog's planner: resume_extractor's pipeline with two steps taken off a CV's critical path. Fog only: the
extractor's own planner (extractor/orchestrator/pipeline.py) is untouched; this wraps it at start.

1. Merge runs on the host, as an internal step like link_prepare. It calls no model, but as a laptop task it waited
   for a free slot behind other CVs' model calls, and its input (every section's extraction) crossed the network
   both ways.
2. Cleanup (contact and school fields) starts as soon as the merge is done, beside skill linking, instead of after
   the profile vectors. Its input is the same: the fields come from the merge, and linking never changes them
   (finalize_skills leaves the profile's metadata alone). persist applies it as before.

   The extractor's planner creates persist once cleanup is done and the profile vectors are made, without looking at
   `place`: that was safe only because cleanup used to start after `place` finished. Here persist waits for `place`.

Before:  merge(laptop) → link ×4 → summaries+place → vectors → cleanup → persist
After:   merge(host)   → link ×4 → summaries+place → vectors → persist
                       ↘ cleanup (beside linking)

Installed with install(): the host's orchestrator container runs `python /fog/planner.py` (host/compose.yml), the
harness calls install() unless FOG_PLANNER=off. tests/test_planner.py fails if a change to extractor/ breaks what this
relies on."""

from __future__ import annotations

import dataclasses

FLAG = "fog_planner"


def _on_host(task):
    """The merge as an internal step: the host builds its input from the database when it runs it (run_merge)."""
    return dataclasses.replace(task, kind="internal", input={}, requirements={})


async def early_cleanup_task(conn, job):
    """cleanup_task, from the merge's profile instead of finalize_skills' (same contact and school fields)."""
    from orchestrator import pipeline as p

    job_id = str(job["id"])
    profile = p.CandidateProfile.model_validate((await p.outputs(conn, job_id, "merge"))[0]["output"]["profile"])
    inp = p.CleanupInput(
        fields=p.CleanupFields(**p._cleanup_source(profile)),
        cv_language=profile.metadata.cv_language,
        establishments=p.ESTABLISHMENTS,
    )
    return p.NewTask(
        p.task_id(job_id, "cleanup"),
        "cleanup",
        "finalize",
        "llm",
        inp.model_dump(),
        requirements={"pii": True},
        est_work_units=900,
    )


async def run_merge(app, conn, job) -> dict:
    """The merge on the host: the input a laptop would have received, through the same handler."""
    from core.handlers import Context
    from core.registry import run_task
    from orchestrator import pipeline as p

    task = await p.merge_task(app, conn, job)
    result = await run_task("merge", task.input, Context())
    if result.error_code:
        raise p.TaskFailure(result.error_code, result.error_detail or "merge failed", retry=True)
    return result.output


def install() -> bool:
    """Wraps orchestrator.pipeline.plan and registers the internal merge. Idempotent. Returns False if already on."""
    from orchestrator import pipeline as p
    from orchestrator import runtime

    if getattr(p.plan, FLAG, False):
        return False
    base = p.plan

    async def plan(app, conn, job, tasks):
        decision = await base(app, conn, job, tasks)
        if job["profile"] not in ("staged", "one_shot") or isinstance(decision, p.Fail):
            return decision  # relink jobs, offers and failures: as the extractor does
        by = p._by_type(tasks)
        new = [_on_host(t) if t.type == "merge" and t.kind != "internal" else t for t in decision or []]
        place = by.get("place", [])
        if place and not p._done(place):
            new = [t for t in new if t.type != "persist"]  # the profile isn't complete until skills are placed
        if p._ok(by.get("merge", [])) and "cleanup" not in by and not any(t.type == "cleanup" for t in new):
            new.append(await early_cleanup_task(conn, job))
        return new or None

    setattr(plan, FLAG, True)
    plan.base = base
    p.plan = plan
    runtime.INTERNAL["merge"] = run_merge
    return True


def uninstall() -> bool:
    """The extractor's planner again (the harness compares both). Returns False if it wasn't installed."""
    from orchestrator import pipeline as p
    from orchestrator import runtime

    if not getattr(p.plan, FLAG, False):
        return False
    p.plan = p.plan.base
    runtime.INTERNAL.pop("merge", None)
    return True


def main() -> None:
    """The orchestrator with the fog's planner (the host's orchestrator container: python /fog/planner.py)."""
    import asyncio
    import logging

    install()
    logging.getLogger("orchestrator").info("fog planner: merge on the host, cleanup beside skill linking")
    from orchestrator.__main__ import main as orchestrator_main

    asyncio.run(orchestrator_main())


if __name__ == "__main__":
    main()
