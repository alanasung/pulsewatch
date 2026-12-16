# pulsewatch

A small self-hosted uptime monitor. It probes HTTP and TCP endpoints on a schedule, stores every result in SQLite, sends one alert when something goes down (and one when it recovers), and exposes Prometheus metrics.

The point of the project is the production details: timeouts, retries, alert fatigue, clean shutdowns, and the question of who monitors the monitor.

## Features

- **HTTP and TCP probes** with per-target interval, timeout and retries (exponential backoff)
- **Alerting without noise:** a target is only marked DOWN after N failed checks in a row, and you get one alert per outage, not one per check
- **Webhook alerts** to Discord or Slack, retried with backoff when the webhook is temporarily failing
- **Incident log:** every outage is recorded with start, end and duration, and the status API reports mean time to recovery (MTTR)
- **JSON API:** current status, 24 h uptime and latency, per-target history
- **`/metrics`** in Prometheus text format
- **`/healthz`** so something outside can check that pulsewatch itself is alive
- A small **status page** at `/` that refreshes every 10 seconds
- A full **production stack** in Docker Compose: nginx reverse proxy (HTTPS via Let's Encrypt, rate limiting), Prometheus with alert rules, Alertmanager sending them to Discord, and a provisioned Grafana dashboard
- **Continuous deployment** to a VPS: after CI passes on `main`, GitHub Actions SSHes in, redeploys, runs a smoke test, and rolls back automatically if it fails
- Runs under **Docker** (with a `HEALTHCHECK`) or **systemd** (with sandboxing), and shuts down cleanly on `SIGTERM`
- Old results are pruned automatically (default: 7 days)

## Quick start

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp config.example.toml config.toml
pulsewatch --config config.toml
```

Then:

```bash
curl localhost:8080/status
curl localhost:8080/targets/example-site/history?hours=1
curl localhost:8080/metrics
curl localhost:8080/healthz
```

To get alerts in Discord or Slack, create an incoming webhook and run with `PULSEWATCH_WEBHOOK_URL=<url>`.

### Full stack with Docker Compose

```bash
cp .env.example .env   # once; add your Discord webhook URL to get alerts
docker compose up -d --build
scripts/smoke-test.sh http://localhost
```

| URL | What |
| --- | --- |
| http://localhost | Status page |
| http://localhost/status | JSON API |
| http://localhost/grafana | Grafana dashboard (anonymous read-only) |

Only nginx is published to the host. Prometheus scrapes `/metrics` over the internal Docker network, and nginx blocks `/metrics` from outside. Edit `config.docker.toml` to change targets.

### Production on a VPS

1. On a fresh Ubuntu server, as root: `scripts/setup-vps.sh <your repo url>` (installs Docker, enables the firewall, creates a `deploy` user, clones the repo).
2. Point a domain at the server, put it in `deploy/nginx/prod/pulsewatch.conf`, and fill in `.env` from `.env.example`.
3. `docker compose -f docker-compose.prod.yml up -d --build`. The nginx-certbot container gets the HTTPS certificate itself.
4. For automatic deploys, add the repo secrets `SSH_HOST`, `SSH_USER` and `SSH_PRIVATE_KEY`. Every green CI run on `main` then runs `scripts/redeploy.sh` on the server.

### systemd on a VM

See the comments at the top of [`deploy/pulsewatch.service`](deploy/pulsewatch.service).

## Configuration

```toml
[settings]
failure_threshold = 3      # failed probes in a row before a DOWN alert
retention_days = 7

[[targets]]
name = "my-api"
kind = "http"              # or "tcp" with host + port
url = "https://api.example.com/health"
interval_s = 30
timeout_s = 5
retries = 2
expect_status = 200
```

The config is validated at startup; bad values stop the program with a clear message (exit code 2).

## API

| Endpoint | Returns |
| --- | --- |
| `GET /status` | Every target: state, last check, last error, 24 h uptime %, average latency, and 7-day MTTR |
| `GET /targets/{name}/history?hours=24` | Raw results, newest first (max 720 hours) |
| `GET /incidents?limit=50` | Outages, newest first, with duration; ongoing ones have `ended_at: null` |
| `GET /metrics` | Prometheus metrics: `pulsewatch_up`, `pulsewatch_latency_ms`, `pulsewatch_probe_latency_ms` (histogram), `pulsewatch_checks_total`, `pulsewatch_alerts_total` |
| `GET /healthz` | 200 if a probe finished recently, otherwise 503 |

## Development

```bash
pytest -q --cov=pulsewatch     # real sockets on localhost, no internet needed; 85% coverage required
ruff check . && ruff format --check .
mypy pulsewatch --strict
python scripts/loadtest.py --targets 1000 --slow   # see LOADTEST.md
```

CI runs lint, strict type checking and tests (with a coverage floor) on Python 3.11 to 3.13, runs `shellcheck` on the scripts, and brings up the whole Compose stack to run `scripts/smoke-test.sh` against it.

## Design

See [DESIGN.md](DESIGN.md) for how it fits together, why each choice was made, and known limitations.
