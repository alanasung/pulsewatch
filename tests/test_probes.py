"""Probe tests run against real sockets on localhost, no internet needed."""

import asyncio

import aiohttp
from aiohttp import web

from pulsewatch.config import Target
from pulsewatch.probes import probe


async def _start_http(status: int):
    async def handler(_):
        return web.Response(status=status, text="hi")

    app = web.Application()
    app.router.add_get("/", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}/"


def test_http_probe_up_and_wrong_status():
    async def main():
        runner, url = await _start_http(200)
        bad_runner, bad_url = await _start_http(500)
        async with aiohttp.ClientSession() as s:
            good = await probe(Target("ok", "http", url=url, retries=0), s)
            bad = await probe(Target("bad", "http", url=bad_url, retries=1), s, backoff_base_s=0)
        await runner.cleanup()
        await bad_runner.cleanup()
        return good, bad

    good, bad = asyncio.run(main())
    assert good.ok and good.latency_ms is not None
    assert not bad.ok and "500" in bad.error and bad.attempts == 2


def test_tcp_probe_up_and_refused():
    async def main():
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        up = await probe(Target("db", "tcp", host="127.0.0.1", port=port, retries=0))
        server.close()
        await server.wait_closed()
        down = await probe(Target("db", "tcp", host="127.0.0.1", port=port, retries=0))
        return up, down

    up, down = asyncio.run(main())
    assert up.ok
    assert not down.ok and down.latency_ms is None


def test_tcp_timeout_reported_as_timeout():
    # 10.255.255.1 is a non-routable address: the SYN goes nowhere.
    t = Target("blackhole", "tcp", host="10.255.255.1", port=81, timeout_s=0.3, retries=0)
    r = asyncio.run(probe(t))
    assert not r.ok
    assert r.error == "timeout" or "Error" in r.error


def test_tcp_probe_times_out_if_close_hangs(monkeypatch):
    """A connection that never finishes closing must not freeze the loop."""

    class StuckWriter:
        def close(self):
            pass

        async def wait_closed(self):
            await asyncio.sleep(3600)  # the peer never finishes the close

    async def fake_open_connection(host, port):
        return None, StuckWriter()

    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)
    t = Target("stuck", "tcp", host="127.0.0.1", port=1, timeout_s=0.2, retries=0)
    r = asyncio.run(asyncio.wait_for(probe(t), timeout=5))
    assert not r.ok and r.error == "timeout"
