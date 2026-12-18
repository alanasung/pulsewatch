"""The scheduler: one asyncio task per target, plus a cleanup task.

Each target loops forever: probe -> save -> update alert state -> maybe alert
-> sleep until the next interval. Targets run independently, so one slow
target never delays another.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Callable

import aiohttp

from .alerts import AlertTracker, State, WebhookNotifier
from .config import Config, Target
from .metrics import Metrics
from .probes import probe
from .store import Store

log = logging.getLogger(__name__)


def make_session() -> aiohttp.ClientSession:
    """The shared HTTP client for all probes.

    aiohttp allows only 100 open connections by default. Requests over the
    limit wait in a queue, and that waiting counts against the probe's
    timeout, so with many slow targets healthy ones get reported as timing
    out. The load test (scripts/loadtest.py) showed exactly that: 500 targets
    answering in 1-3 s gave about 17% false failures. Each target has at most
    one probe in flight (config enforces timeout < interval), so concurrency
    is already capped at the number of targets and the limit can go.
    """
    connector = aiohttp.TCPConnector(limit=0)
    return aiohttp.ClientSession(connector=connector, headers={"User-Agent": "pulsewatch/0.1"})


class Monitor:
    def __init__(self, config: Config, store: Store, session: aiohttp.ClientSession):
        self.config = config
        self.store = store
        self.session = session
        self.tracker = AlertTracker(config.settings.failure_threshold)
        self.notifier = WebhookNotifier(config.settings.webhook_url, session)
        self.metrics = Metrics()
        self.last_tick = time.monotonic()  # updated after every probe; read by /healthz
        self._tasks: list[asyncio.Task[None]] = []

    async def _db(self, fn: Callable[..., object], *args: object) -> None:
        """Run a blocking store write off the event loop, and never let it fail the caller.

        A full disk or a locked database must not stop alerts from going
        out: losing a history row is far less bad than missing an outage.
        """
        try:
            await asyncio.to_thread(fn, *args)
        except Exception:
            self.metrics.record_db_error()
            log.exception("database write failed (%s)", getattr(fn, "__name__", fn))

    async def run_once(self, target: Target) -> None:
        result = await probe(target, self.session)
        self.last_tick = time.monotonic()

        await self._db(self.store.save, result)
        self.metrics.record(result.target, result.ok, result.latency_ms)

        event = self.tracker.observe(result)
        if event is not None:
            self.metrics.record_alert(event.target)
            if event.new_state == State.DOWN:
                await self._db(self.store.open_incident, event.target, event.since, result.error)
            else:
                await self._db(self.store.close_incident, event.target, event.at)
            await self.notifier.send(event)

        level = logging.DEBUG if result.ok else logging.INFO
        log.log(
            level,
            "%s ok=%s latency=%s err=%s",
            target.name,
            result.ok,
            result.latency_ms,
            result.error,
        )

    async def _loop(self, target: Target) -> None:
        # Random start offset so 20 targets with the same interval
        # don't all fire in the same instant.
        await asyncio.sleep(random.uniform(0, min(target.interval_s, 5)))
        while True:
            started = time.monotonic()
            try:
                await self.run_once(target)
            except Exception:  # log and keep the loop alive
                log.exception("unexpected error probing %s", target.name)
            # Sleep for what's left of the interval, so the cadence stays steady
            # even when a probe takes a few seconds.
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(0.0, target.interval_s - elapsed))

    async def _prune_loop(self) -> None:
        keep_s = self.config.settings.retention_days * 86400
        while True:
            # Without this try, one locked-database error would end the task
            # silently and the database would grow forever.
            try:
                deleted = await asyncio.to_thread(self.store.prune, keep_s)
                if deleted:
                    log.info("pruned %d old results", deleted)
            except Exception:
                self.metrics.record_db_error()
                log.exception("prune failed; will retry in an hour")
            await asyncio.sleep(3600)

    def start(self) -> None:
        for target in self.config.targets:
            self._tasks.append(asyncio.create_task(self._loop(target), name=target.name))
        self._tasks.append(asyncio.create_task(self._prune_loop(), name="prune"))
        log.info("monitoring %d targets", len(self.config.targets))

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
