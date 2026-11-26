"""Skill-links runs: new tools and groups (orchestrator/groups.py), then broader links (broader.py), then implies links
(implies.py), then the certificates students wrote (certificates.py), one run at a time, each recorded in
skill_link_runs (migration 0023).

An admin starts one from the Skill links page (`POST /admin/skill-links/propose`), and the extractor starts one itself
when a CV is uploaded (`on_upload`, from the inbox and the HTTP submit) and either:

- many CVs came in since the last run: uploads (new CVs and CVs uploaded again; offers and relinks don't count) at
  least SKILL_LINKS_AUTO_SHARE of the profiles there are, and never fewer than SKILL_LINKS_AUTO_MIN_CVS;
- or more than SKILL_LINKS_AUTO_DAYS went by since the last run.

Checked on upload, not on a timer: the extractor sleeps when idle (scale to zero) and wakes for CVs, and a week with no
CV has nothing new to link anyway. A run keeps it awake until it ends (inbox `hold_while`).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging

log = logging.getLogger(__name__)

STALE_H = 6  # a run unfinished after this long died with its process: another may start
CV_PROFILES = ("staged", "one_shot")


async def since_last(pool) -> dict:
    """The last run (its start), the CVs uploaded since, how many profiles there are, whether a run is going on, and the
    database's time: the runs' times are its own, so the time since the last run is counted by its clock, not ours."""
    row = await pool.fetchrow(
        """WITH last AS (SELECT max(started_at) AS at FROM skill_link_runs)
           SELECT last.at, now() AS now,
                  (SELECT count(*) FROM jobs WHERE profile = ANY($2::text[]) AND source <> 'relink'
                     AND created_at > coalesce(last.at, '-infinity'))::int AS cvs,
                  (SELECT count(*) FROM profiles)::int AS profiles,
                  (SELECT count(*) FROM skill_link_runs WHERE finished_at IS NULL
                     AND started_at > now() - make_interval(hours => $1))::int AS running
           FROM last""",
        STALE_H,
        list(CV_PROFILES),
    )
    return dict(row)


def due(state: dict, settings, now: dt.datetime) -> str | None:
    """Why an automatic run is due ("cvs" or "week"), or None."""
    if state["running"]:
        return None
    if state["cvs"] >= max(settings.skill_links_auto_min_cvs, settings.skill_links_auto_share * state["profiles"]):
        return "cvs"
    if state["at"] is None or (now - state["at"]).total_seconds() > settings.skill_links_auto_days * 86400:
        return "week"
    return None


async def start(app, limit: int, trigger: str) -> bool:
    """Starts a run in the background unless one is going on (here or on another replica). Returns whether it did."""
    running = getattr(app, "skill_links_run", None)
    if running is not None and not running.done():
        return False
    cvs = (await since_last(app.pool))["cvs"]
    run_id = await app.pool.fetchval(
        """INSERT INTO skill_link_runs(trigger, cvs) SELECT $1, $2
           WHERE NOT EXISTS (SELECT 1 FROM skill_link_runs WHERE finished_at IS NULL
                             AND started_at > now() - make_interval(hours => $3))
           RETURNING id""",
        trigger,
        cvs,
        STALE_H,
    )
    if run_id is None:
        return False
    work = run(app, run_id, max(1, min(limit, 200)))
    if app.settings.inbox_hold_until_settled and getattr(app, "inbox", None):
        work = app.inbox.hold_while(work)  # kept awake until the run ends (no job holds it)
    app.skill_links_run = asyncio.create_task(work)
    return True


async def run(app, run_id: int, limit: int) -> None:
    """Every step, one after the other; a step's failure never stops the next. Records what each did."""
    from orchestrator import broader, certificates, groups, implies

    auto = app.settings.skill_links_auto_approve
    result: dict = {}
    for name, step in (
        ("groups", groups.run),
        ("broader", broader.run),
        ("implies", implies.run),
        ("certificates", certificates.run),
    ):
        try:
            result[name] = await step(app, limit, auto=auto)
        except Exception as e:
            log.exception("skill links: %s failed", name)
            result[name] = {"error": type(e).__name__}
    await app.pool.execute("UPDATE skill_link_runs SET finished_at = now(), result = $2 WHERE id = $1", run_id, result)
    log.info("skill links run %d: %s", run_id, result)


async def check(app) -> str | None:
    """Starts a run if one is due (module docstring). Returns why it started one, or None."""
    if not app.settings.skill_links_auto_run or app.llm is None or app.embedder is None:
        return None
    state = await since_last(app.pool)
    reason = due(state, app.settings, state["now"])
    if reason and await start(app, app.settings.skill_links_auto_limit, f"auto:{reason}"):
        log.info("skill links: automatic run started (%s)", reason)
        return reason
    return None


def on_upload(app, profile: str = "staged") -> None:
    """A CV was uploaded: checks in the background whether a run is due, never holding the upload up."""
    if profile not in CV_PROFILES or not app.settings.skill_links_auto_run:
        return

    async def safe() -> None:
        try:
            await check(app)
        except Exception:
            log.exception("skill links: automatic check failed")

    task = asyncio.create_task(safe())
    app._skill_links_checks = getattr(app, "_skill_links_checks", set())
    app._skill_links_checks.add(task)  # held, so it isn't collected mid-check
    task.add_done_callback(app._skill_links_checks.discard)
