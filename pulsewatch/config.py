"""Load and validate the TOML config file.

Validation happens once, at startup, so a typo in the config fails loudly
before any probes run instead of crashing a probe loop at 3 a.m.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    """Raised when the config file is missing a field or has a bad value."""


@dataclass(frozen=True)
class Target:
    name: str
    kind: str  # "http" or "tcp"
    interval_s: float = 30.0
    timeout_s: float = 5.0
    retries: int = 2
    # http only
    url: str | None = None
    expect_status: int = 200
    # tcp only
    host: str | None = None
    port: int | None = None


@dataclass(frozen=True)
class Settings:
    db_path: str = "pulsewatch.db"
    listen_host: str = "127.0.0.1"
    listen_port: int = 8080
    failure_threshold: int = 3
    retention_days: int = 7
    webhook_url: str | None = None


@dataclass(frozen=True)
class Config:
    settings: Settings
    targets: list[Target] = field(default_factory=list)


TARGET_KEYS = {
    "name",
    "kind",
    "interval_s",
    "timeout_s",
    "retries",
    "url",
    "expect_status",
    "host",
    "port",
}
SETTINGS_KEYS = {"db_path", "listen_host", "listen_port", "failure_threshold", "retention_days"}


def _check_keys(section: str, raw: dict[str, Any], allowed: set[str]) -> None:
    # A typo like "interval = 10" would otherwise be silently ignored and the
    # default used instead, which is a very confusing bug to chase.
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(f"{section}: unknown key(s) {sorted(unknown)}")


def _build_target(raw: dict[str, Any]) -> Target:
    name = raw.get("name")
    kind = raw.get("kind")
    if not name:
        raise ConfigError("every target needs a 'name'")
    if kind not in ("http", "tcp"):
        raise ConfigError(f"target {name!r}: kind must be 'http' or 'tcp', got {kind!r}")
    _check_keys(f"target {name!r}", raw, TARGET_KEYS)

    target = Target(
        name=name,
        kind=kind,
        interval_s=float(raw.get("interval_s", 30)),
        timeout_s=float(raw.get("timeout_s", 5)),
        retries=int(raw.get("retries", 2)),
        url=raw.get("url"),
        expect_status=int(raw.get("expect_status", 200)),
        host=raw.get("host"),
        port=raw.get("port"),
    )

    if kind == "http" and not str(target.url or "").startswith(("http://", "https://")):
        raise ConfigError(f"target {name!r}: http targets need a 'url' starting with http(s)://")
    if kind == "tcp" and (not target.host or not target.port):
        raise ConfigError(f"target {name!r}: tcp targets need 'host' and 'port'")
    if kind == "tcp" and not (isinstance(target.port, int) and 1 <= target.port <= 65535):
        raise ConfigError(f"target {name!r}: port must be a whole number from 1 to 65535")
    if target.timeout_s <= 0:
        raise ConfigError(f"target {name!r}: timeout_s must be positive")
    if target.timeout_s >= target.interval_s:
        # Otherwise a slow target could have two probes in flight at once.
        raise ConfigError(f"target {name!r}: timeout_s must be smaller than interval_s")
    if target.retries < 0:
        raise ConfigError(f"target {name!r}: retries can't be negative")
    return target


def parse_config(data: dict[str, Any]) -> Config:
    try:
        return _parse(data)
    except (TypeError, ValueError) as exc:
        # e.g. interval_s = "ten": report it as a config error (exit code 2),
        # not as a crash with a traceback.
        if isinstance(exc, ConfigError):
            raise
        raise ConfigError(f"invalid value: {exc}") from exc


def _parse(data: dict[str, Any]) -> Config:
    unknown_sections = set(data) - {"settings", "targets"}
    if unknown_sections:
        raise ConfigError(f"unknown section(s) {sorted(unknown_sections)}")
    raw_settings = data.get("settings", {})
    _check_keys("[settings]", raw_settings, SETTINGS_KEYS)
    settings = Settings(
        db_path=raw_settings.get("db_path", Settings.db_path),
        listen_host=raw_settings.get("listen_host", Settings.listen_host),
        listen_port=int(raw_settings.get("listen_port", Settings.listen_port)),
        failure_threshold=int(raw_settings.get("failure_threshold", Settings.failure_threshold)),
        retention_days=int(raw_settings.get("retention_days", Settings.retention_days)),
        # Secrets come from the environment, never from a file in git.
        webhook_url=os.environ.get("PULSEWATCH_WEBHOOK_URL") or None,
    )
    if settings.failure_threshold < 1:
        raise ConfigError("failure_threshold must be at least 1")
    if settings.retention_days < 1:
        raise ConfigError("retention_days must be at least 1")

    targets = [_build_target(t) for t in data.get("targets", [])]
    if not targets:
        raise ConfigError("config has no [[targets]]")

    names = [t.name for t in targets]
    duplicates = {n for n in names if names.count(n) > 1}
    if duplicates:
        raise ConfigError(f"duplicate target names: {sorted(duplicates)}")

    return Config(settings=settings, targets=targets)


def load_config(path: str | Path) -> Config:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"config file not found: {path}")
    with path.open("rb") as f:
        return parse_config(tomllib.load(f))
