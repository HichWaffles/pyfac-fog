"""The inbox keeps draining when it may not create its queues (Azure: the app's roles only cover the messages)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from azure.core.exceptions import HttpResponseError

from orchestrator.inbox import Inbox


class RefusingQueue:
    queue_name = "resume-submissions"

    async def create_queue(self):
        raise HttpResponseError(message="This request is not authorized to perform this operation.")


async def test_a_refused_create_queue_does_not_stop_the_inbox():
    inbox = Inbox.__new__(Inbox)
    inbox.queue = inbox.poison = RefusingQueue()
    inbox.held = {}
    inbox.app = SimpleNamespace(settings=SimpleNamespace(inbox_poll_s=0.01, inbox_visibility_s=300))
    drained = asyncio.Event()

    async def drain_once():
        drained.set()
        return 0

    inbox.drain_once = drain_once
    task = asyncio.create_task(inbox.run())
    try:
        await asyncio.wait_for(drained.wait(), timeout=2)
    finally:
        task.cancel()
    assert not task.done() or task.cancelled()
