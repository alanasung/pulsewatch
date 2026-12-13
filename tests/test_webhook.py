"""WebhookNotifier against a real local HTTP server that fails on purpose."""

import asyncio

import aiohttp
from aiohttp import web

from pulsewatch.alerts import AlertEvent, State, WebhookNotifier

EVENT = AlertEvent("api", State.DOWN, "api is DOWN", since=0.0, at=0.0)


async def _server(statuses: list[int]):
    """Answers each POST with the next status in the list; records the bodies."""
    received = []

    async def handler(request):
        received.append(await request.json())
        return web.Response(status=statuses[min(len(received) - 1, len(statuses) - 1)])

    app = web.Application()
    app.router.add_post("/hook", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}/hook", received


def _run(statuses, attempts=3):
    async def main():
        runner, url, received = await _server(statuses)
        async with aiohttp.ClientSession() as s:
            ok = await WebhookNotifier(url, s, attempts=attempts, backoff_base_s=0).send(EVENT)
        await runner.cleanup()
        return ok, received

    return asyncio.run(main())


def test_delivers_first_time():
    ok, received = _run([200])
    assert ok and len(received) == 1
    assert received[0] == {"content": "api is DOWN", "text": "api is DOWN"}


def test_retries_server_errors_then_succeeds():
    ok, received = _run([500, 503, 200])
    assert ok and len(received) == 3


def test_gives_up_after_max_attempts():
    ok, received = _run([500], attempts=3)
    assert not ok and len(received) == 3


def test_does_not_retry_client_errors():
    ok, received = _run([400])
    assert not ok and len(received) == 1


def test_retries_rate_limit():
    ok, received = _run([429, 200])
    assert ok and len(received) == 2


def test_no_url_means_no_request():
    async def main():
        async with aiohttp.ClientSession() as s:
            return await WebhookNotifier(None, s).send(EVENT)

    assert asyncio.run(main()) is False


def test_failure_log_does_not_leak_the_secret_webhook_url(caplog):
    async def main():
        async with aiohttp.ClientSession() as s:
            # A malformed URL makes aiohttp raise an error whose text holds the URL.
            url = "http://[bad-host/services/SECRET-TOKEN"
            return await WebhookNotifier(url, s, attempts=1, backoff_base_s=0).send(EVENT)

    assert asyncio.run(main()) is False
    assert "webhook failed" in caplog.text
    assert "SECRET-TOKEN" not in caplog.text
