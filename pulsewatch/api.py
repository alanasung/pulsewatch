"""HTTP API: status, history, health and Prometheus metrics."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from aiohttp import web

from .monitor import Monitor

MONITOR_KEY = web.AppKey("monitor", Monitor)
STATIC_DIR = Path(__file__).parent / "static"
INDEX_HTML = STATIC_DIR / "index.html"

# Sent with every response. The CSP only allows scripts, styles and fetches
# from this same origin, so even if an attacker got HTML into the page, an
# inline <script> or a script from another site would not run.
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _monitor(request: web.Request) -> Monitor:
    return request.app[MONITOR_KEY]


async def index(request: web.Request) -> web.FileResponse:
    """The human-facing status page. It is static HTML that calls /status."""
    return web.FileResponse(INDEX_HTML)


async def healthz(request: web.Request) -> web.Response:
    """Is pulsewatch itself healthy? Unhealthy if no probe finished recently.

    This answers "who monitors the monitor?": point an outside checker
    (or Docker's HEALTHCHECK) at this endpoint.
    """
    mon = _monitor(request)
    shortest = min(t.interval_s for t in mon.config.targets)
    stale_after = shortest * 3 + 30
    # Monotonic clock: it never jumps when NTP corrects the system time, so a
    # clock change can't fake an outage or hide a real hang.
    age = time.monotonic() - mon.last_tick
    body = {"ok": age < stale_after, "seconds_since_last_probe": round(age, 1)}
    return web.json_response(body, status=200 if body["ok"] else 503)


async def status(request: web.Request) -> web.Response:
    mon = _monitor(request)
    # Three queries in total, however many targets there are.
    latest = {row["target"]: row for row in await asyncio.to_thread(mon.store.latest)}
    summaries = await asyncio.to_thread(mon.store.summaries, 86400)
    mttrs = await asyncio.to_thread(mon.store.mean_times_to_recovery, 7 * 86400)
    out = []
    for target in mon.config.targets:
        row = latest.get(target.name)
        summary = summaries.get(target.name)
        out.append(
            {
                "target": target.name,
                "kind": target.kind,
                "state": mon.tracker.state.get(target.name, "unknown"),
                "last_checked": row["ts"] if row else None,
                "last_latency_ms": row["latency_ms"] if row else None,
                "last_error": row["error"] if row else None,
                "uptime_24h_pct": summary.uptime_pct if summary else None,
                "avg_latency_24h_ms": summary.avg_latency_ms if summary else None,
                "mttr_7d_s": mttrs.get(target.name),
            }
        )
    return web.json_response(out)


async def history(request: web.Request) -> web.Response:
    mon = _monitor(request)
    name = request.match_info["name"]
    if name not in {t.name for t in mon.config.targets}:
        raise web.HTTPNotFound(text=f"unknown target {name!r}")
    try:
        hours = float(request.query.get("hours", "24"))
    except ValueError:
        raise web.HTTPBadRequest(text="hours must be a number") from None
    if not 0 < hours <= 24 * 30:
        raise web.HTTPBadRequest(text="hours must be between 0 and 720")
    rows = await asyncio.to_thread(mon.store.history, name, hours * 3600)
    return web.json_response(rows)


async def incidents(request: web.Request) -> web.Response:
    """Outages, newest first. Open ones have ended_at and duration_s set to null."""
    try:
        limit = int(request.query.get("limit", "50"))
    except ValueError:
        raise web.HTTPBadRequest(text="limit must be an integer") from None
    if not 1 <= limit <= 500:
        raise web.HTTPBadRequest(text="limit must be between 1 and 500")
    rows = await asyncio.to_thread(_monitor(request).store.incidents, limit)
    return web.json_response(rows)


async def metrics(request: web.Request) -> web.Response:
    text = _monitor(request).metrics.render()
    return web.Response(text=text, content_type="text/plain", charset="utf-8")


async def _add_security_headers(request: web.Request, response: web.StreamResponse) -> None:
    # A signal, not a middleware, so it also covers file responses and errors.
    response.headers.update(SECURITY_HEADERS)


def create_app(monitor: Monitor) -> web.Application:
    app = web.Application()
    app[MONITOR_KEY] = monitor
    app.on_response_prepare.append(_add_security_headers)
    app.add_routes(
        [
            web.get("/", index),
            web.get("/healthz", healthz),
            web.get("/status", status),
            web.get("/targets/{name}/history", history),
            web.get("/incidents", incidents),
            web.get("/metrics", metrics),
            web.static("/static", STATIC_DIR),
        ]
    )
    return app
