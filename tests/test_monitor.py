"""Monitor.run_once end to end with a real (closed) TCP port."""

import asyncio
import socket

import aiohttp

from pulsewatch.config import parse_config
from pulsewatch.monitor import Monitor


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_outage_opens_and_closes_an_incident(make_store):
    port = _free_port()  # nothing listening: connections are refused

    async def main():
        cfg = parse_config(
            {
                "settings": {"failure_threshold": 2},
                "targets": [
                    {
                        "name": "db",
                        "kind": "tcp",
                        "host": "127.0.0.1",
                        "port": port,
                        "retries": 0,
                        "timeout_s": 1,
                        "interval_s": 5,
                    }
                ],
            }
        )
        store = make_store()
        target = cfg.targets[0]
        async with aiohttp.ClientSession() as session:
            mon = Monitor(cfg, store, session)
            await mon.run_once(target)
            assert store.incidents() == []  # one failure is below the threshold
            await mon.run_once(target)
            assert len(store.incidents()) == 1 and store.incidents()[0]["ended_at"] is None

            server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", port)
            await mon.run_once(target)
            server.close()
            await server.wait_closed()
        return store.incidents()

    incidents = asyncio.run(main())
    assert len(incidents) == 1
    assert incidents[0]["ended_at"] is not None and incidents[0]["duration_s"] >= 0
    assert "ConnectionRefused" in incidents[0]["reason"]


def test_start_runs_loops_and_stop_cancels_them(make_store):
    port = _free_port()

    async def main():
        cfg = parse_config(
            {
                "targets": [
                    {
                        "name": "db",
                        "kind": "tcp",
                        "host": "127.0.0.1",
                        "port": port,
                        "retries": 0,
                        "timeout_s": 0.2,
                        "interval_s": 0.3,
                    }
                ],
            }
        )
        store = make_store()
        async with aiohttp.ClientSession() as session:
            mon = Monitor(cfg, store, session)
            mon.start()
            # jitter is up to min(interval, 5) = 0.3 s, so a few probes fit in 1.5 s
            await asyncio.sleep(1.5)
            await mon.stop()
            assert mon._tasks == []
        return store.history("db", since_s=60)

    results = asyncio.run(main())
    assert len(results) >= 3
    assert all(r["ok"] == 0 for r in results)


def test_loop_survives_unexpected_errors(make_store, monkeypatch):
    async def main():
        cfg = parse_config(
            {
                "targets": [
                    {
                        "name": "db",
                        "kind": "tcp",
                        "host": "127.0.0.1",
                        "port": 1,
                        "timeout_s": 0.1,
                        "interval_s": 0.2,
                    }
                ],
            }
        )
        async with aiohttp.ClientSession() as session:
            mon = Monitor(cfg, make_store(), session)
            calls = 0

            async def broken(target):
                nonlocal calls
                calls += 1
                raise RuntimeError("bug")

            monkeypatch.setattr(mon, "run_once", broken)
            mon.start()
            await asyncio.sleep(1.0)
            await mon.stop()
            return calls

    assert asyncio.run(main()) >= 2  # kept looping after the first exception


def test_session_has_no_connection_limit():
    # Regression test: aiohttp's default limit of 100 caused false timeouts
    # under load (see scripts/loadtest.py and LOADTEST.md).
    from pulsewatch.monitor import make_session

    async def main():
        async with make_session() as session:
            return session.connector.limit

    assert asyncio.run(main()) == 0


def test_alerts_still_fire_when_database_writes_fail(make_store, monkeypatch):
    port = _free_port()
    sent = []

    async def main():
        cfg = parse_config(
            {
                "settings": {"failure_threshold": 1},
                "targets": [
                    {
                        "name": "db",
                        "kind": "tcp",
                        "host": "127.0.0.1",
                        "port": port,
                        "retries": 0,
                        "timeout_s": 1,
                        "interval_s": 5,
                    }
                ],
            }
        )
        store = make_store()

        def broken_save(*args):
            raise OSError("disk full")

        monkeypatch.setattr(store, "save", broken_save)
        monkeypatch.setattr(store, "open_incident", broken_save)
        async with aiohttp.ClientSession() as session:
            mon = Monitor(cfg, store, session)

            async def fake_send(event):
                sent.append(event)
                return True

            monkeypatch.setattr(mon.notifier, "send", fake_send)
            await mon.run_once(cfg.targets[0])
            return mon.metrics.render()

    text = asyncio.run(main())
    assert len(sent) == 1 and sent[0].target == "db"  # alert went out anyway
    assert "pulsewatch_db_errors_total 2" in text  # save + open_incident both failed


def test_prune_loop_survives_database_errors(make_store, monkeypatch):
    async def main():
        cfg = parse_config(
            {"targets": [{"name": "db", "kind": "tcp", "host": "127.0.0.1", "port": 1}]}
        )
        async with aiohttp.ClientSession() as session:
            store = make_store()
            mon = Monitor(cfg, store, session)
            calls = 0

            def broken_prune(older_than_s):
                nonlocal calls
                calls += 1
                raise RuntimeError("database is locked")

            sleeps = 0

            async def fast_sleep(_seconds):
                nonlocal sleeps
                sleeps += 1
                if sleeps >= 3:
                    raise asyncio.CancelledError
                await real_sleep(0)

            real_sleep = asyncio.sleep
            monkeypatch.setattr(store, "prune", broken_prune)
            monkeypatch.setattr("pulsewatch.monitor.asyncio.sleep", fast_sleep)
            try:
                await mon._prune_loop()
            except asyncio.CancelledError:
                pass
            return calls, mon.metrics.render()

    calls, metrics = asyncio.run(main())
    assert calls == 3  # kept retrying after each failure
    assert "pulsewatch_db_errors_total 3" in metrics
