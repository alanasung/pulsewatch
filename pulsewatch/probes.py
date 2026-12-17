"""Probes: check one target once and report whether it is up.

A probe never raises. Every failure (timeout, refused connection, bad status)
becomes a ProbeResult with ok=False and an error string, so the scheduler loop
can't be killed by one bad target.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import aiohttp

from .config import Target


@dataclass(frozen=True)
class ProbeResult:
    target: str
    ts: float  # unix time the probe started
    ok: bool
    latency_ms: float | None  # None when we never got a response
    error: str | None = None
    attempts: int = 1


async def _http_once(session: aiohttp.ClientSession, target: Target) -> str | None:
    """Return None if healthy, otherwise a short error description."""
    assert target.url is not None  # guaranteed by config validation
    timeout = aiohttp.ClientTimeout(total=target.timeout_s)
    async with session.get(target.url, timeout=timeout, allow_redirects=True) as resp:
        if resp.status != target.expect_status:
            return f"status {resp.status}, expected {target.expect_status}"
    return None


async def _tcp_once(target: Target) -> str | None:
    """Healthy means the TCP handshake completed within the timeout."""
    # The timeout covers connect *and* close: a close that never finishes
    # would otherwise freeze this target's loop forever, silently.
    async with asyncio.timeout(target.timeout_s):
        _reader, writer = await asyncio.open_connection(target.host, target.port)
        writer.close()
        await writer.wait_closed()
    return None


def _describe(exc: BaseException) -> str:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    return f"{type(exc).__name__}: {exc}".strip()


async def probe(
    target: Target,
    session: aiohttp.ClientSession | None = None,
    backoff_base_s: float = 0.5,
) -> ProbeResult:
    """Probe a target, retrying with exponential backoff before giving up.

    Retries smooth over one dropped packet; the alerting layer handles
    "down for real" by requiring several failed *probes* in a row.
    """
    started = time.time()
    error: str | None = None
    attempts = 0

    for attempt in range(target.retries + 1):
        attempts = attempt + 1
        t0 = time.perf_counter()
        try:
            if target.kind == "http":
                if session is None:
                    raise RuntimeError("http probe needs an aiohttp session")
                error = await _http_once(session, target)
            else:
                error = await _tcp_once(target)
        except Exception as exc:  # a probe must never raise
            error = _describe(exc)
        latency_ms = (time.perf_counter() - t0) * 1000

        if error is None:
            return ProbeResult(target.name, started, True, round(latency_ms, 2), None, attempts)

        if attempt < target.retries:
            await asyncio.sleep(backoff_base_s * (2**attempt))  # 0.5s, 1s, 2s...

    return ProbeResult(target.name, started, False, None, error, attempts)
