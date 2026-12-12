"""Run the real program as a subprocess: startup, serving, and clean shutdown."""

import json
import signal
import socket
import subprocess
import sys
import time
import urllib.request


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _write_config(tmp_path, port: int) -> str:
    path = tmp_path / "config.toml"
    path.write_text(
        f"""
[settings]
db_path = "{tmp_path / "pw.db"}"
listen_port = {port}

[[targets]]
name = "closed"
kind = "tcp"
host = "127.0.0.1"
port = {_free_port()}
interval_s = 1
timeout_s = 0.5
retries = 0
"""
    )
    return str(path)


def test_starts_serves_and_exits_cleanly_on_sigterm(tmp_path):
    port = _free_port()
    log_path = tmp_path / "stderr.log"
    log_file = log_path.open("w")  # a file, not a pipe, so logs can never fill a buffer
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pulsewatch",
            "--config",
            _write_config(tmp_path, port),
            "--log-format",
            "json",
        ],
        stderr=log_file,
    )
    try:
        deadline = time.time() + 10
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/status") as resp:
                    status = json.load(resp)
                if status[0]["last_checked"] is not None:
                    break
            except OSError:
                pass
            assert time.time() < deadline, "pulsewatch never served a probe result"
            time.sleep(0.2)
        assert status[0]["target"] == "closed"

        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        log_file.close()

    lines = log_path.read_text().splitlines()
    logs = [json.loads(line) for line in lines if line.startswith("{")]
    assert any(entry["msg"] == "shutting down" for entry in logs)


def test_bad_config_exits_with_code_2(tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text('[[targets]]\nname = "x"\nkind = "ftp"\n')
    result = subprocess.run(
        [sys.executable, "-m", "pulsewatch", "--config", str(bad)],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2
    assert "kind must be" in result.stderr
