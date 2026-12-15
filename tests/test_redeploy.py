"""Run the real scripts/redeploy.sh against a throwaway git repo.

`docker compose` and the smoke test are replaced by tiny fakes, so this
tests the script's decisions (deploy, roll back, report) without Docker.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REDEPLOY = Path(__file__).parent.parent / "scripts" / "redeploy.sh"

# Fails `up` when the checked-out commit contains a BROKEN_BUILD file.
FAKE_COMPOSE = """#!/usr/bin/env bash
if [ "$1" = up ] && [ -f BROKEN_BUILD ]; then echo "build error" >&2; exit 1; fi
exit 0
"""
# Fails when the checked-out commit contains a BROKEN_SMOKE file.
FAKE_SMOKE = """#!/usr/bin/env bash
[ ! -f BROKEN_SMOKE ]
"""


def git(cwd, *args):
    out = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return out.stdout.strip()


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A fake VPS checkout whose origin has one good commit deployed."""
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(var, "test")

    origin, dev, app, bin_dir = (tmp_path / d for d in ("origin.git", "dev", "app", "bin"))
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(dev))
    (dev / "scripts").mkdir()
    shutil.copy(REDEPLOY, dev / "scripts" / "redeploy.sh")
    (dev / "scripts" / "smoke-test.sh").write_text(FAKE_SMOKE)
    (dev / "scripts" / "smoke-test.sh").chmod(0o755)
    (dev / ".env").write_text("DOMAIN=example.com\n")
    git(dev, "add", "-A")
    git(dev, "commit", "-q", "-m", "good")
    git(dev, "push", "-q", "origin", "HEAD:main")
    git(tmp_path, "clone", "-q", str(origin), str(app))

    bin_dir.mkdir()
    for name, body in (("fake-compose", FAKE_COMPOSE), ("docker", "#!/bin/sh\nexit 0\n")):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    run_env = {
        **os.environ,
        "APP_DIR": str(app),
        "COMPOSE": str(bin_dir / "fake-compose"),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
    }
    return dev, app, run_env


def push(dev, filename):
    (dev / filename).write_text("x")
    git(dev, "add", "-A")
    git(dev, "commit", "-q", "-m", f"add {filename}")
    git(dev, "push", "-q", "origin", "HEAD:main")
    return git(dev, "rev-parse", "HEAD")


def redeploy(app, env):
    return subprocess.run(
        ["bash", "scripts/redeploy.sh"], cwd=app, env=env, capture_output=True, text=True
    )


def test_good_commit_deploys(server):
    dev, app, env = server
    new = push(dev, "feature.txt")
    result = redeploy(app, env)
    assert result.returncode == 0, result.stderr
    assert git(app, "rev-parse", "HEAD") == new


@pytest.mark.parametrize("breakage", ["BROKEN_SMOKE", "BROKEN_BUILD"])
def test_broken_commit_rolls_back(server, breakage):
    dev, app, env = server
    good = git(app, "rev-parse", "HEAD")
    push(dev, breakage)
    result = redeploy(app, env)
    assert result.returncode == 1
    assert "rollback ok" in result.stderr
    # The server's checkout is back on the good commit, so the next deploy's
    # "previous" is a commit that actually works.
    assert git(app, "rev-parse", "HEAD") == good
