"""Maintenance a person runs on purpose (`python -m orchestrator.cli quarantine orphans`). Nothing in storage expires
on a timer, so the one kind of file nothing accounts for is removed by hand: an orphan in `quarantine`, written by the
site just before its queue message failed to send (the student got an error and uploaded again)."""
from __future__ import annotations

import datetime as dt

import asyncpg


async def quarantine_orphans(pool: asyncpg.Pool, blobs, *, queued_messages: int | None, older_than_s: float,
                             delete: bool) -> dict:
    """Quarantine files no job points at, older than `older_than_s`. Only while the submission queue is empty: a
    queued message may still be on its way to becoming the job of a file that looks orphaned now. Files of erased
    submissions whose message never came, and of messages moved to the poison queue (never processable), count as
    orphans. Lists them, and deletes them only with `delete`."""
    if queued_messages:
        return {"skipped": f"the submission queue holds {queued_messages} message(s); run again once it is empty"}
    files = await blobs.list("quarantine")
    async with pool.acquire() as conn:
        known = {r["blob_key"] for r in await conn.fetch("SELECT blob_key FROM jobs WHERE blob_key LIKE 'quarantine/%'")}
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=older_than_s)
    orphans = sorted(key for key, modified in files if key not in known and modified < cutoff)
    if delete:
        for key in orphans:
            await blobs.delete(key)
    return {"quarantine_files": len(files), "orphans": orphans, "deleted": len(orphans) if delete else 0}


async def queued_message_count(settings) -> int | None:
    """Messages in the submission queue (visible or being handled), or None when there is no queue (dev)."""
    if settings.inbox_backend != "azure_queue":
        return None
    from azure.storage.queue.aio import QueueClient
    if settings.azure_storage_connection_string:
        queue = QueueClient.from_connection_string(settings.azure_storage_connection_string, settings.inbox_queue)
    else:
        from azure.identity.aio import DefaultAzureCredential
        queue = QueueClient(settings.queue_account_url, settings.inbox_queue, credential=DefaultAzureCredential())
    async with queue:
        return (await queue.get_queue_properties()).approximate_message_count
