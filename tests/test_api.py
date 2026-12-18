import asyncio
import time

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from pulsewatch.api import create_app
from pulsewatch.config import parse_config
from pulsewatch.monitor import Monitor
from pulsewatch.probes import ProbeResult


def test_endpoints(make_store):
    async def main():
        cfg = parse_config(
            {
                "settings": {},
                "targets": [{"name": "web", "kind": "http", "url": "http://x"}],
            }
        )
        store = make_store()
        async with aiohttp.ClientSession() as session:
            mon = Monitor(cfg, store, session)
            r = ProbeResult("web", 1e10, True, 5.0)  # far-future ts keeps it in every window
            store.save(r)
            mon.metrics.record("web", True, 5.0)
            mon.tracker.observe(r)

            async with TestClient(TestServer(create_app(mon))) as client:
                page = await client.get("/")
                assert page.status == 200 and "pulsewatch" in await page.text()
                assert page.headers["Content-Security-Policy"].startswith("default-src 'self'")
                assert page.headers["X-Content-Type-Options"] == "nosniff"
                js = await client.get("/static/app.js")
                assert js.status == 200 and "textContent" in await js.text()
                health = await client.get("/healthz")
                status = await (await client.get("/status")).json()
                hist = await client.get("/targets/web/history?hours=1")
                missing = await client.get("/targets/nope/history")
                assert "Content-Security-Policy" in missing.headers  # errors get headers too
                bad = await client.get("/targets/web/history?hours=abc")
                metrics = await (await client.get("/metrics")).text()
                store.open_incident("web", 1e10 - 60, "timeout")
                incidents = await (await client.get("/incidents?limit=5")).json()
                bad_limit = await client.get("/incidents?limit=0")
                assert incidents[0]["target"] == "web" and incidents[0]["ended_at"] is None
                assert bad_limit.status == 400
                return health.status, status, hist.status, missing.status, bad.status, metrics

    health, status, hist, missing, bad, metrics = asyncio.run(main())
    assert health == 200
    assert status[0]["state"] == "up" and status[0]["last_latency_ms"] == 5.0
    assert "mttr_7d_s" in status[0]
    assert hist == 200 and missing == 404 and bad == 400
    assert 'pulsewatch_up{target="web"} 1' in metrics


def test_healthz_ignores_wall_clock_jumps(make_store, monkeypatch):
    """NTP moving the system clock must not make a healthy monitor look dead."""

    async def main():
        cfg = parse_config({"targets": [{"name": "web", "kind": "http", "url": "http://x"}]})
        async with aiohttp.ClientSession() as session:
            mon = Monitor(cfg, make_store(), session)
            async with TestClient(TestServer(create_app(mon))) as client:
                real_time = time.time
                monkeypatch.setattr(time, "time", lambda: real_time() + 3600)
                return (await client.get("/healthz")).status

    assert asyncio.run(main()) == 200
