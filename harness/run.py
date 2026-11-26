"""Fog scenarios on one machine (harness/fleet.py): simulated laptops against the real orchestrator, with checks.

    python -m harness.run                   every scenario
    python -m harness.run pause drop        just these
    python -m harness.run --cvs 12 steady   more CVs

Each scenario prints a timeline, who ran what, and PASS/FAIL checks; the exit code is 1 when a check fails.
Reports also go to harness/out/<scenario>.md."""

from __future__ import annotations

import argparse
import asyncio
import collections
import statistics
import sys
import tempfile
from pathlib import Path

from harness.fleet import Fleet, Laptop

OUT = Path(__file__).resolve().parent / "out"


class Checks:
    def __init__(self):
        self.items: list[tuple[bool, str]] = []

    def __call__(self, ok: bool, text: str) -> None:
        self.items.append((bool(ok), text))

    @property
    def ok(self) -> bool:
        return all(ok for ok, _ in self.items)


def all_done(check: Checks, states: dict) -> None:
    done = sum(s == "completed" for s in states.values())
    check(done == len(states), f"every CV completed ({done}/{len(states)})")


# ── scenarios: each sets up laptops, drives events, and checks the outcome ─────────────────────────────────
async def steady(fleet: Fleet, cvs: int, check: Checks) -> list:
    for name in ("amel", "badr", "chiraz"):
        await fleet.add(Laptop(name))
    jobs = await fleet.submit(cvs)
    all_done(check, await fleet.wait(jobs))
    attempts = await fleet.attempts(jobs)
    used = {a["who"] for a in attempts if a["outcome"] == "succeeded"}
    check({"amel", "badr", "chiraz"} <= used, f"work spread over all three laptops ({', '.join(sorted(used))})")
    return jobs


async def slow_and_flaky(fleet: Fleet, cvs: int, check: Checks) -> list:
    await fleet.add(Laptop("fast", latency_ms=300))
    await fleet.add(Laptop("slow", latency_ms=3000))
    await fleet.add(Laptop("flaky", latency_ms=300, failure_rate=0.4))
    jobs = await fleet.submit(cvs)
    all_done(check, await fleet.wait(jobs, timeout=180))
    won = collections.Counter(a["who"] for a in await fleet.attempts(jobs) if a["outcome"] == "succeeded")
    check(won["fast"] > won["slow"], f"the fast laptop did more than the slow one ({won['fast']} vs {won['slow']})")
    check(won["fast"] > won["flaky"], f"the fast laptop did more than the flaky one ({won['fast']} vs {won['flaky']})")
    return jobs


async def battery(fleet: Fleet, cvs: int, check: Checks) -> list:
    await fleet.add(Laptop("plugged"))
    await fleet.add(Laptop("unplugged-20", battery=20))
    await fleet.add(Laptop("unplugged-80", battery=80))
    jobs = await fleet.submit(cvs)
    all_done(check, await fleet.wait(jobs))
    who = collections.Counter(a["who"] for a in await fleet.attempts(jobs))
    check(who["unplugged-20"] == 0, f"the laptop unplugged at 20 % got no work ({who['unplugged-20']} tasks)")
    check(who["unplugged-80"] > 0, f"the laptop unplugged at 80 % still helped ({who['unplugged-80']} tasks)")
    status = await fleet.status("unplugged-20")
    check(status["battery"] == {"level": 20, "charging": False}, "its status page shows the battery")
    return jobs


async def pause(fleet: Fleet, cvs: int, check: Checks) -> list:
    await fleet.add(Laptop("amel"))
    await fleet.add(Laptop("badr"))
    jobs = await fleet.submit(cvs)
    await asyncio.sleep(1.5)
    paused_at = (await fleet.control("badr", "pause")) and fleet.log[-1][0]
    status = await fleet.status("badr")
    check(status["paused"] and status["paused_by"] == "laptop", "the status page says paused by the laptop")
    await asyncio.sleep(4)
    resumed_at = (await fleet.control("badr", "resume")) and fleet.log[-1][0]
    all_done(check, await fleet.wait(jobs))
    during = [
        a for a in await fleet.attempts(jobs) if a["who"] == "badr" and paused_at + 0.5 < a["assigned"] < resumed_at
    ]
    check(not during, f"no task reached the paused laptop ({len(during)} did)")
    check(not (fleet.laptops["badr"].agent.dir / "paused").exists(), "resuming clears the saved pause")
    return jobs


async def drop(fleet: Fleet, cvs: int, check: Checks) -> list:
    await fleet.add(Laptop("amel"))
    badr = Laptop("badr")
    await fleet.add(badr)
    jobs = await fleet.submit(cvs)
    await asyncio.sleep(1.5)
    await fleet.drop("badr")
    await asyncio.sleep(8)
    await fleet.add(badr, rejoin=True)
    all_done(check, await fleet.wait(jobs, timeout=180))
    check(fleet.laptops["badr"].agent.state == "connected", "the laptop came back with its saved identity")
    return jobs


async def stop(fleet: Fleet, cvs: int, check: Checks) -> list:
    await fleet.add(Laptop("amel"))
    await fleet.add(Laptop("badr", latency_ms=2500))
    jobs = await fleet.submit(cvs)
    await asyncio.sleep(2)
    running = len(fleet.laptops["badr"].agent.running)
    await fleet.stop("badr")
    all_done(check, await fleet.wait(jobs))
    handed = [a for a in await fleet.attempts(jobs) if a["who"] == "badr" and a["error_code"] == "released"]
    check(len(handed) >= min(running, 1), f"the stopped laptop handed its running tasks back ({len(handed)})")
    return jobs


SCENARIOS = {
    "steady": steady,
    "slow-and-flaky": slow_and_flaky,
    "battery": battery,
    "pause": pause,
    "drop": drop,
    "stop": stop,
}


# ── report ─────────────────────────────────────────────────────────────────────────────────────────────────
async def report(name: str, fleet: Fleet, jobs: list, check: Checks) -> str:
    attempts = await fleet.attempts(jobs)
    seconds = await fleet.job_seconds(jobs)
    lines = [f"# {name}", ""]
    if seconds:
        lines.append(
            f"{len(jobs)} CVs · median {statistics.median(seconds):.1f} s per CV · slowest {seconds[-1]:.1f} s"
        )
        lines.append("")
    lines += ["| who | succeeded | failed | timeout | cancelled/superseded | hedges |", "|---|---|---|---|---|---|"]
    by = collections.defaultdict(collections.Counter)
    for a in attempts:
        by[a["who"]][a["outcome"]] += 1
        by[a["who"]]["hedge"] += a["purpose"] == "hedge"
    for who, c in sorted(by.items()):
        lines.append(
            f"| {who} | {c['succeeded']} | {c['failed'] + c['invalid']} | {c['timeout']} | "
            f"{c['cancelled'] + c['superseded']} | {c['hedge']} |"
        )
    lines += ["", "Timeline:", ""] + [f"- {t:5.1f} s  {text}" for t, text in fleet.log]
    lines += ["", "Checks:", ""] + [f"- {'PASS' if ok else 'FAIL'}  {text}" for ok, text in check.items]
    return "\n".join(lines) + "\n"


async def run(names: list[str], cvs: int) -> bool:
    OUT.mkdir(exist_ok=True)
    ok = True
    for name in names:
        check = Checks()
        with tempfile.TemporaryDirectory(prefix=f"fog-{name}-") as tmp:
            async with Fleet(Path(tmp)) as fleet:
                jobs = await SCENARIOS[name](fleet, cvs, check)
                text = await report(name, fleet, jobs, check)
        (OUT / f"{name}.md").write_text(text, encoding="utf-8")
        print(text)
        ok = ok and check.ok
    return ok


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("scenarios", nargs="*", metavar="scenario", help=", ".join(SCENARIOS))
    p.add_argument("--cvs", type=int, default=6)
    args = p.parse_args()
    names = args.scenarios or list(SCENARIOS)
    if unknown := [n for n in names if n not in SCENARIOS]:
        p.error(f"unknown scenario {', '.join(unknown)} (choose from {', '.join(SCENARIOS)})")
    sys.exit(0 if asyncio.run(run(names, args.cvs)) else 1)


if __name__ == "__main__":
    main()
