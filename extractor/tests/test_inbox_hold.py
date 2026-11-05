"""Holding background work that is not a job (a skill-links run) awake on a scaled-to-zero app: no Azurite, no Postgres."""
from __future__ import annotations

import asyncio
import base64
import json
import uuid

from orchestrator.inbox import Inbox


class FakeQueue:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[dict] = []
        self.fail = fail

    async def send_message(self, content: str) -> None:
        if self.fail:
            raise RuntimeError("queue down")
        self.sent.append(json.loads(base64.b64decode(content)))


def inbox(queue: FakeQueue) -> Inbox:
    box = object.__new__(Inbox)               # only what hold_while and _settled use
    box.queue, box.awake, box.held = queue, set(), {}
    return box


async def test_background_work_is_held_until_it_ends():
    box = inbox(FakeQueue())
    started, finish = asyncio.Event(), asyncio.Event()

    async def work():
        started.set()
        await finish.wait()
        return "done"

    task = asyncio.create_task(box.hold_while(work()))
    await started.wait()
    [message] = box.queue.sent
    token = uuid.UUID(message["job_id"])
    assert message["type"] == "resume"
    assert not await box._settled(token), "held while the work runs"
    finish.set()
    assert await task == "done"
    assert token not in box.awake, "released once it ends: the next renewal deletes its message"


async def test_background_work_runs_even_when_the_queue_is_down():
    box = inbox(FakeQueue(fail=True))

    async def work():
        return 42

    assert await box.hold_while(work()) == 42
    assert not box.awake
