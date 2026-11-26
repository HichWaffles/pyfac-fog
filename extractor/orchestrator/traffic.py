"""What comes into the orchestrator and goes out of it, for the fog's orchestrator view (Requests tab): every HTTP API
call, every laptop enrollment, certificate renewal and source download, and every message of every laptop session,
both ways. Metadata only (who, what, which task type, how big, how long, how it ended), never a CV's content or a
task's data. Kept in memory, the latest MAX events; the dashboard reads them with GET /admin/traffic?after=<seq>."""

from __future__ import annotations

import time
from collections import deque

MAX = 4000


class Traffic:
    def __init__(self, size: int = MAX):
        self.events: deque[dict] = deque(maxlen=size)
        self.seq = 0

    def note(
        self,
        direction: str,
        channel: str,
        peer: str,
        what: str,
        *,
        status: str | int | None = None,
        ms: float | None = None,
        size: int | None = None,
        task: str | None = None,
        detail: str | None = None,
        routine: bool = False,
    ) -> None:
        """direction: "in" (to the orchestrator) or "out"; channel: http, session, enroll, renew, source.
        routine: the steady background (heartbeats, pings, the dashboard's polling), which the page can hide."""
        self.seq += 1
        self.events.append(
            {
                "seq": self.seq,
                "at": round(time.time(), 3),
                "dir": direction,
                "channel": channel,
                "peer": peer,
                "what": what,
                "status": status,
                "ms": None if ms is None else round(ms, 1),
                "bytes": size,
                "task": task,
                "detail": (detail or None) and str(detail)[:200],
                "routine": routine,
            }
        )

    def since(self, seq: int, limit: int = 600) -> dict:
        events = [e for e in self.events if e["seq"] > seq]
        return {"seq": self.seq, "events": events[-limit:], "kept": len(self.events), "max": self.events.maxlen}
