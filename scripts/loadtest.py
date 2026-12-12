"""How many targets can one pulsewatch process handle?

Starts a local fake service with N endpoints (each answers after a random
20-200 ms delay), points pulsewatch at all of them, runs for a while, and
reports throughput, schedule lateness, CPU and memory.

Usage: python scripts/loadtest.py --targets 500 --interval 10 --duration 60
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import random
import resource
import statistics
import tempfile
import time
from pathlib import Path

import aiohttp
from aiohttp import web

from pulsewatch.config import parse_config
from pulsewatch.monitor import Monitor, make_session
from pulsewatch.store import Store

DELAY_S = (0.02, 0.2)


async def fake_service() -> tuple[web.AppRunner, int]:
    async def handler(_: web.Request) -> web.Response:
        await asyncio.sleep(random.uniform(*DELAY_S))  # pretend to do work
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get("/{n}", handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]


async def run(n_targets: int, interval: float, duration: float, conn_limit: int) -> None:
    runner, port = await fake_service()
    cfg = parse_config(
        {
            "targets": [
                {
                    "name": f"t{i}",
                    "kind": "http",
                    "url": f"http://127.0.0.1:{port}/{i}",
                    "interval_s": interval,
                    "timeout_s": min(5.0, interval / 2),
                    "retries": 0,
                }
                for i in range(n_targets)
            ]
        }
    )
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(str(Path(tmp) / "load.db"))
        # By default use exactly the session pulsewatch uses in production.
        session_cm = (
            make_session()
            if conn_limit < 0
            else aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=conn_limit))
        )
        async with session_cm as session:
            mon = Monitor(cfg, store, session)
            cpu0 = time.process_time()
            t0 = time.time()
            mon.start()
            await asyncio.sleep(duration)
            await mon.stop()
            wall = time.time() - t0
            cpu = time.process_time() - cpu0

        # Lateness: how far each gap between probes of a target exceeds the interval.
        lateness = []
        ok = total = 0
        for target in cfg.targets:
            rows = sorted(store.history(target.name, since_s=wall + 60), key=lambda r: r["ts"])
            total += len(rows)
            ok += sum(r["ok"] for r in rows)
            for a, b in zip(rows, rows[1:], strict=False):
                lateness.append(max(0.0, (b["ts"] - a["ts"]) - interval) * 1000)
        store.close()
    await runner.cleanup()

    expected = n_targets * duration / interval
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    p95_late = statistics.quantiles(lateness, n=20)[18] if len(lateness) >= 20 else 0.0
    limit = "none (pulsewatch default)" if conn_limit < 0 else conn_limit
    print(
        f"targets:            {n_targets} every {interval:g}s for {duration:g}s,"
        f" service delay {DELAY_S[0]:g}-{DELAY_S[1]:g}s, connection limit {limit}"
    )
    print(
        f"probes completed:   {total} (~{expected:.0f} expected), {ok} ok,"
        f" {total - ok} failed ({100 * (total - ok) / max(total, 1):.1f}%)"
    )
    print(f"probes per second:  {total / wall:.1f}")
    print(f"schedule lateness:  p95 {p95_late:.0f} ms, max {max(lateness, default=0):.0f} ms")
    print(f"CPU:                {100 * cpu / wall:.1f}% of one core")
    print(f"peak memory (RSS):  {rss_mb:.0f} MB (includes the fake service)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--targets", type=int, default=500)
    parser.add_argument("--interval", type=float, default=10)
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--slow", action="store_true", help="fake service takes 1-3 s")
    parser.add_argument(
        "--connection-limit",
        type=int,
        default=-1,
        help="override the connection limit (100 = aiohttp's default); -1 = what pulsewatch uses",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)  # hide per-target alert logs
    if args.slow:
        global DELAY_S
        DELAY_S = (1.0, 3.0)
    asyncio.run(run(args.targets, args.interval, args.duration, args.connection_limit))


if __name__ == "__main__":
    main()
