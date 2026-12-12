import pytest

from pulsewatch.config import ConfigError, parse_config


def base(**target):
    t = {"name": "site", "kind": "http", "url": "https://example.com", **target}
    return {"targets": [t]}


def test_defaults_applied():
    cfg = parse_config(base())
    assert cfg.settings.failure_threshold == 3
    assert cfg.targets[0].interval_s == 30


def test_tcp_needs_host_and_port():
    with pytest.raises(ConfigError, match="host"):
        parse_config({"targets": [{"name": "db", "kind": "tcp", "host": "x"}]})


def test_timeout_must_be_less_than_interval():
    with pytest.raises(ConfigError, match="timeout_s"):
        parse_config(base(interval_s=5, timeout_s=5))


def test_duplicate_names_rejected():
    data = base()
    data["targets"].append(dict(data["targets"][0]))
    with pytest.raises(ConfigError, match="duplicate"):
        parse_config(data)


def test_webhook_comes_from_env(monkeypatch):
    monkeypatch.setenv("PULSEWATCH_WEBHOOK_URL", "https://hooks.example/abc")
    assert parse_config(base()).settings.webhook_url == "https://hooks.example/abc"


@pytest.mark.parametrize(
    "target, message",
    [
        ({"kind": "http", "url": "https://x"}, "name"),
        ({"name": "a", "kind": "ftp"}, "kind must be"),
        ({"name": "a", "kind": "http"}, "url"),
        ({"name": "a", "kind": "http", "url": "https://x", "retries": -1}, "retries"),
    ],
)
def test_invalid_targets(target, message):
    with pytest.raises(ConfigError, match=message):
        parse_config({"targets": [target]})


def test_no_targets_and_bad_threshold():
    with pytest.raises(ConfigError, match="no"):
        parse_config({})
    with pytest.raises(ConfigError, match="failure_threshold"):
        parse_config({"settings": {"failure_threshold": 0}, **base()})


def test_load_config_from_file(tmp_path):
    from pulsewatch.config import load_config

    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "missing.toml")
    path = tmp_path / "c.toml"
    path.write_text('[[targets]]\nname = "a"\nkind = "tcp"\nhost = "h"\nport = 1\n')
    assert load_config(path).targets[0].port == 1


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"interval": 10}, "unknown key"),  # typo for interval_s
        ({"timeout_s": 0}, "positive"),
        ({"timeout_s": "fast"}, "invalid value"),
        ({"url": "example.com"}, "http"),
    ],
)
def test_more_invalid_http_targets(extra, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(base(**extra))


def test_tcp_port_range_and_unknown_sections():
    with pytest.raises(ConfigError, match="65535"):
        parse_config({"targets": [{"name": "a", "kind": "tcp", "host": "h", "port": 70000}]})
    with pytest.raises(ConfigError, match="unknown section"):
        parse_config({"setting": {}, **base()})
    with pytest.raises(ConfigError, match="unknown key"):
        parse_config({"settings": {"retention": 3}, **base()})
    with pytest.raises(ConfigError, match="retention_days"):
        parse_config({"settings": {"retention_days": 0}, **base()})
