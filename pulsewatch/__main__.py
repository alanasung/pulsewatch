"""Entry point: python -m pulsewatch --config config.toml"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys

from aiohttp import web

from .api import create_app
from .config import ConfigError, load_config
from .logs import setup_logging
from .monitor import Monitor, make_session
from .store import Store

log = logging.getLogger("pulsewatch")


async def run(config_path: str) -> None:
    config = load_config(config_path)
    store = Store(config.settings.db_path)

    # systemd and Docker stop services with SIGTERM. Turn it into a clean
    # shutdown so in-flight writes finish and the DB closes properly.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    async with make_session() as session:
        monitor = Monitor(config, store, session)
        runner = web.AppRunner(create_app(monitor))
        await runner.setup()
        site = web.TCPSite(runner, config.settings.listen_host, config.settings.listen_port)
        await site.start()
        log.info("API on http://%s:%d", config.settings.listen_host, config.settings.listen_port)

        monitor.start()
        await stop.wait()

        log.info("shutting down")
        await monitor.stop()
        await runner.cleanup()
    store.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="pulsewatch", description="Small self-hosted uptime monitor"
    )
    parser.add_argument("--config", default="config.toml", help="path to the TOML config")
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--log-format", choices=["text", "json"], default="text")
    args = parser.parse_args()

    setup_logging(args.log_level, args.log_format)
    try:
        asyncio.run(run(args.config))
    except ConfigError as exc:
        log.error("config error: %s", exc)
        sys.exit(2)


if __name__ == "__main__":
    main()
