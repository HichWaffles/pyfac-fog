"""A/B: the extractor's planner against the fog's (pyfac_fog/planner.py), same CVs, same simulated fleet.

    python -m harness.planner_ab                       3 repetitions, both arms, both loads
    python -m harness.planner_ab --reps 5 --latency-ms 800

Two loads, each run for both arms in alternating order (off, on, on, off, …) so drift on the machine hits both:
  one-at-a-time   one CV, then the next: how long one CV takes (the critical path)
  burst           every CV at once: how long the batch takes (the fleet's throughput)

Laptops answer every task after --latency-ms (the agent's --simulate-latency-ms; fake models), so the measure is how
many steps wait on each other, not how fast a model is. Writes harness/out/planner_ab.md and .json, and fails if the
two arms store different profiles for the same CV."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

from harness.fleet import Fleet, Laptop, cv_pdf, submit

OUT = Path(__file__).resolve().parent / "out"
VOLATILE = {"job_id", "source_sha256", "created_at", "provenance", "pipeline_version"}


def fingerprint(profile: dict) -> str:
    """The profile without what differs between two runs of one CV (ids, times)."""

    def strip(x):
        if isinstance(x, dict):
            return {k: strip(v) for k, v in sorted(x.items()) if k not in VOLATILE}
        if isinstance(x, list):
            return [strip(v) for v in x]
        return x

    return hashlib.sha256(json.dumps(strip(profile), sort_keys=True).encode()).hexdigest()[:16]


async def profiles(fleet: Fleet, jobs: list) -> list[str]:
    async with fleet.pool.acquire() as conn:
        rows = {
            r["job_id"]: r["profile"]
            for r in await conn.fetch("SELECT job_id, profile FROM profiles WHERE job_id = ANY($1)", jobs)
        }
    return [fingerprint(rows[j]) if j in rows else "missing" for j in jobs]


async def tail(fleet: Fleet, job) -> float | None:
    """Seconds from the merge's end to persist's end: the part of a CV the fog's planner reorders."""
    async with fleet.pool.acquire() as conn:
        r = await conn.fetchrow(
            """SELECT extract(epoch FROM max(a.finished_at) FILTER (WHERE t.type = 'persist')
                                        - max(a.finished_at) FILTER (WHERE t.type = 'merge')) AS s
            FROM task_attempts a JOIN tasks t ON t.id = a.task_id WHERE t.job_id = $1 AND a.outcome = 'succeeded'""",
            job,
        )
    return float(r["s"]) if r and r["s"] is not None else None


async def one_run(fog: bool, load: str, cvs: int, laptops: int, latency: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="fog-ab-") as tmp:
        async with Fleet(Path(tmp), fog_planner=fog) as fleet:
            for i in range(laptops):
                await fleet.add(Laptop(f"l{i}", latency_ms=latency))
            started = time.time()
            if load == "burst":
                jobs = await fleet.submit(cvs)
                states = await fleet.wait(jobs, timeout=600)
            else:
                jobs, states = [], {}
                for i in range(cvs):
                    job = await submit(fleet.app, cv_pdf(i))
                    jobs.append(job)
                    states |= await fleet.wait([job], timeout=300)
            wall = time.time() - started
            per_cv = await fleet.job_seconds(jobs)
            tails = [s for s in [await tail(fleet, j) for j in jobs] if s is not None]
            attempts = await fleet.attempts(jobs)
            return {
                "fog": fog,
                "load": load,
                "completed": sum(s == "completed" for s in states.values()),
                "cvs": cvs,
                "wall_s": round(wall, 2),
                "per_cv_s": [round(s, 2) for s in per_cv],
                "tail_s": [round(s, 2) for s in tails],
                "profiles": await profiles(fleet, jobs),
                "merge_on": sorted({a["who"] for a in attempts if a["type"] == "merge"}),
                "attempts": len(attempts),
            }


def summary(runs: list[dict]) -> list[str]:
    lines = [
        "| load | planner | runs | CVs done | median s per CV | mean s per CV | median merge→saved s | wall s (mean) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for load in ("one-at-a-time", "burst"):
        for fog in (False, True):
            rs = [r for r in runs if r["load"] == load and r["fog"] == fog]
            if not rs:
                continue
            per = [s for r in rs for s in r["per_cv_s"]]
            tails = [s for r in rs for s in r["tail_s"]]
            lines.append(
                f"| {load} | {'fog' if fog else 'extractor'} | {len(rs)} | "
                f"{sum(r['completed'] for r in rs)}/{sum(r['cvs'] for r in rs)} | "
                f"{statistics.median(per):.2f} | {statistics.mean(per):.2f} | "
                f"{statistics.median(tails) if tails else float('nan'):.2f} | "
                f"{statistics.mean(r['wall_s'] for r in rs):.2f} |"
            )
    return lines


async def main_async(args) -> bool:
    runs = []
    for load in args.loads:
        for rep in range(args.reps):
            order = (False, True) if rep % 2 == 0 else (True, False)
            for fog in order:
                r = await one_run(fog, load, args.cvs, args.laptops, args.latency_ms)
                print(
                    f"{load:14} rep {rep} {'fog      ' if fog else 'extractor'} wall {r['wall_s']:6.2f} s  "
                    f"per CV {statistics.median(r['per_cv_s']) if r['per_cv_s'] else float('nan'):.2f} s  "
                    f"merge on {','.join(r['merge_on'])}",
                    flush=True,
                )
                runs.append(r)
    same = all(a["profiles"] == b["profiles"] for a in runs for b in runs if a["load"] == b["load"])
    complete = all(r["completed"] == r["cvs"] for r in runs)
    lines = [
        "# Planner A/B",
        "",
        f"{args.laptops} simulated laptops, {args.latency_ms} ms per task, {args.cvs} CVs per run, "
        f"{args.reps} repetitions per arm and load (alternating order).",
        "",
    ]
    lines += summary(runs)
    lines += [
        "",
        f"- Every CV completed in every run: {'yes' if complete else 'NO'}",
        f"- Same stored profile for each CV in both planners: {'yes' if same else 'NO'}",
    ]
    OUT.mkdir(exist_ok=True)
    (OUT / "planner_ab.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (OUT / "planner_ab.json").write_text(json.dumps({"args": vars(args), "runs": runs}, indent=1), encoding="utf-8")
    print("\n".join(lines))
    return same and complete


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--cvs", type=int, default=4)
    ap.add_argument("--laptops", type=int, default=3)
    ap.add_argument("--latency-ms", type=int, default=400)
    ap.add_argument("--loads", nargs="+", default=["one-at-a-time", "burst"], choices=["one-at-a-time", "burst"])
    sys.exit(0 if asyncio.run(main_async(ap.parse_args())) else 1)


if __name__ == "__main__":
    main()
