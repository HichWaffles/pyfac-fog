"""The fog scenarios (harness/run.py) against the real orchestrator and Postgres, with fake models."""

from __future__ import annotations

import pytest

from harness.fleet import Fleet
from harness.run import SCENARIOS, Checks

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("name", list(SCENARIOS))
async def test_scenario(name, tmp_path):
    check = Checks()
    async with Fleet(tmp_path) as fleet:
        await SCENARIOS[name](fleet, 4, check)
    failed = [text for ok, text in check.items if not ok]
    assert not failed, failed
