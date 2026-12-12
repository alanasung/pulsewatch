import json
import logging

from pulsewatch.logs import JsonFormatter


def test_json_formatter_outputs_one_json_object():
    record = logging.LogRecord(
        "pulsewatch.monitor", logging.INFO, __file__, 1, "%s is %s", ("api", "up"), None
    )
    entry = json.loads(JsonFormatter().format(record))
    assert entry["level"] == "INFO"
    assert entry["logger"] == "pulsewatch.monitor"
    assert entry["msg"] == "api is up"
    assert entry["ts"].endswith("Z")


def test_json_formatter_includes_traceback():
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", (), sys.exc_info())
    entry = json.loads(JsonFormatter().format(record))
    assert "ValueError: boom" in entry["exc"]


def test_setup_logging_switches_formatter():
    from pulsewatch.logs import setup_logging

    setup_logging("debug", "json")
    root = logging.getLogger()
    assert isinstance(root.handlers[0].formatter, JsonFormatter)
    assert root.level == logging.DEBUG
    setup_logging("info", "text")
    assert not isinstance(root.handlers[0].formatter, JsonFormatter)
