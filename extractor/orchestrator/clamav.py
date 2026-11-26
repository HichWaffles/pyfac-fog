"""clamd INSTREAM client (spec 01 §16.1a): `zINSTREAM\\0`, then chunks prefixed with a 4-byte big-endian
length, then a zero-length chunk. Reply: `stream: OK` or `stream: <signature> FOUND`."""

from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass


@dataclass
class ScanResult:
    clean: bool
    signature: str | None = None


class ScanUnavailable(RuntimeError):
    pass


async def scan_bytes(data: bytes, host: str, port: int, timeout_s: float = 60.0, chunk: int = 64 * 1024) -> ScanResult:
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=10)
    except (TimeoutError, OSError) as exc:
        raise ScanUnavailable(f"clamd unreachable at {host}:{port}: {exc}") from exc
    try:
        writer.write(b"zINSTREAM\0")
        for start in range(0, len(data), chunk):
            part = data[start : start + chunk]
            writer.write(struct.pack(">I", len(part)) + part)
            await writer.drain()
        writer.write(struct.pack(">I", 0))
        await writer.drain()
        reply = (
            (await asyncio.wait_for(reader.read(4096), timeout=timeout_s))
            .rstrip(b"\0")
            .decode(errors="replace")
            .strip()
        )
    except (TimeoutError, OSError) as exc:
        raise ScanUnavailable(f"clamd scan failed: {exc}") from exc
    finally:
        writer.close()
    if reply.endswith("OK"):
        return ScanResult(clean=True)
    if reply.endswith("FOUND"):
        return ScanResult(clean=False, signature=reply.removeprefix("stream:").removesuffix("FOUND").strip())
    raise ScanUnavailable(f"clamd error: {reply}")


async def ping(host: str, port: int, timeout_s: float = 3.0) -> bool:
    """clamd answers `zPING\0` with PONG once its signatures are loaded (for the admin app's health view)."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout_s)
    except (TimeoutError, OSError):
        return False
    try:
        writer.write(b"zPING\0")
        await writer.drain()
        return (await asyncio.wait_for(reader.read(64), timeout=timeout_s)).rstrip(b"\0").strip() == b"PONG"
    except (TimeoutError, OSError):
        return False
    finally:
        writer.close()


async def wait_ready(host: str, port: int, max_s: float) -> bool:
    """True once clamd answers PING, waiting up to max_s: after a cold start (scale to zero) it needs about a minute
    to load its signatures, and a CV that arrives meanwhile waits for it instead of failing into a retry backoff."""
    deadline = asyncio.get_running_loop().time() + max_s
    while True:
        if await ping(host, port):
            return True
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(3)
