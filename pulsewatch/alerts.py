"""Decide when to alert, and send the alert.

The decision logic (AlertTracker) is pure: no network, no clock. That makes
it easy to unit-test every transition. Sending (WebhookNotifier) is separate.

States per target:
    UNKNOWN --ok--> UP
    UP --N failures in a row--> DOWN   (send one "down" alert)
    DOWN --first ok--> UP              (send one "recovered" alert)

Requiring N failures in a row stops one flaky probe from paging anyone,
and alerting only on *transitions* means a 2-hour outage sends 1 alert,
not 240.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from enum import StrEnum

import aiohttp

from .probes import ProbeResult

log = logging.getLogger(__name__)


class State(StrEnum):
    UNKNOWN = "unknown"
    UP = "up"
    DOWN = "down"


@dataclass(frozen=True)
class AlertEvent:
    target: str
    new_state: State
    message: str
    # When the outage began: the first failed probe of the streak. For a
    # recovery event, it's when the outage that just ended began.
    since: float
    at: float  # timestamp of the probe that caused this event


class AlertTracker:
    def __init__(self, failure_threshold: int):
        self.failure_threshold = failure_threshold
        self.state: dict[str, State] = {}
        self.consecutive_failures: dict[str, int] = {}
        self.first_failure_ts: dict[str, float] = {}

    def observe(self, result: ProbeResult) -> AlertEvent | None:
        """Feed one probe result in; get an AlertEvent back only on a state change."""
        name = result.target
        current = self.state.get(name, State.UNKNOWN)

        if result.ok:
            self.consecutive_failures[name] = 0
            self.state[name] = State.UP
            since = self.first_failure_ts.pop(name, result.ts)
            if current == State.DOWN:
                minutes = (result.ts - since) / 60
                return AlertEvent(
                    name,
                    State.UP,
                    f"{name} recovered after {minutes:.1f} min ({result.latency_ms} ms)",
                    since=since,
                    at=result.ts,
                )
            return None

        fails = self.consecutive_failures.get(name, 0) + 1
        self.consecutive_failures[name] = fails
        # setdefault keeps the timestamp of the *first* failure in the streak.
        since = self.first_failure_ts.setdefault(name, result.ts)
        if fails >= self.failure_threshold and current != State.DOWN:
            self.state[name] = State.DOWN
            return AlertEvent(
                name,
                State.DOWN,
                f"{name} is DOWN after {fails} failed checks: {result.error}",
                since=since,
                at=result.ts,
            )
        return None


class WebhookNotifier:
    """POSTs alerts as JSON. Works with Discord ("content") and Slack ("text").

    Retries with backoff on errors that might be temporary (network errors,
    5xx, 429 rate limits) and gives up straight away on other 4xx, because
    sending the same bad request again won't fix it.
    """

    def __init__(
        self,
        url: str | None,
        session: aiohttp.ClientSession,
        attempts: int = 3,
        backoff_base_s: float = 1.0,
    ):
        self.url = url
        self.session = session
        self.attempts = attempts
        self.backoff_base_s = backoff_base_s

    async def _post_once(self, url: str, payload: dict[str, str]) -> tuple[bool, bool]:
        """Returns (delivered, worth_retrying)."""
        try:
            timeout = aiohttp.ClientTimeout(total=5)
            async with self.session.post(url, json=payload, timeout=timeout) as resp:
                if resp.status < 300:
                    return True, False
                log.error("webhook returned %s", resp.status)
                return False, resp.status >= 500 or resp.status == 429
        except Exception as exc:  # a broken webhook must not stop monitoring
            # Only the exception type: some aiohttp errors include the full URL,
            # and a Slack/Discord webhook URL is a secret (anyone with it can post).
            log.error("webhook failed: %s", type(exc).__name__)
            return False, True

    async def send(self, event: AlertEvent) -> bool:
        log.warning("ALERT %s", event.message)  # always log, even with no webhook
        if not self.url:
            return False
        payload = {"content": event.message, "text": event.message}
        for attempt in range(self.attempts):
            delivered, retry = await self._post_once(self.url, payload)
            if delivered:
                return True
            if not retry or attempt == self.attempts - 1:
                break
            await asyncio.sleep(self.backoff_base_s * (2**attempt))  # 1s, 2s, ...
        log.error("giving up on alert for %s after %d attempt(s)", event.target, attempt + 1)
        return False
