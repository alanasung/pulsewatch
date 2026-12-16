# Design

## How it fits together

```
config.toml ──> config.py (validate once at startup)
                    │
                    ▼
            monitor.py: one asyncio task per target
              loop: probe ─> save ─> update alert state ─> maybe alert ─> sleep
                │          │              │                     │
           probes.py   store.py       alerts.py            alerts.py
          (HTTP/TCP)   (SQLite)    AlertTracker (pure)   WebhookNotifier
                │                         │
                └──────── metrics.py <────┘
                              │
            api.py (aiohttp): /status /targets/{name}/history /metrics /healthz
```

Everything above runs in one process on one asyncio event loop. Around it, the deployed stack looks like this:

```
internet ──443──> nginx (TLS, rate limit, blocks /metrics)
                    ├── /          ──> pulsewatch:8080 (status page + API)
                    └── /grafana/  ──> grafana:3000 ──> prometheus:9090
                                                          │ scrapes every 15 s
                                                          └──> pulsewatch:8080/metrics

git push ─> CI (lint, tests, shellcheck, full-stack smoke test)
              └─ green on main ─> deploy workflow ─SSH─> scripts/redeploy.sh
                                                         (pull, rebuild, smoke test, roll back on failure)
```

## Decisions and why

| Decision | Why | Trade-off |
| --- | --- | --- |
| asyncio, one task per target | Probes are network-bound waiting; async handles many at once on one thread. Independent tasks mean a slow target can't delay others. | Blocking calls would freeze everything, so SQLite goes through `asyncio.to_thread`. |
| Retries inside a probe *and* a failure threshold across probes | Retries absorb one dropped packet in seconds. The threshold confirms a real outage over minutes. | Detection delay is about `threshold × interval` (90 s with defaults). |
| Alert only on state transitions | A 2-hour outage sends 1 alert, not 240. Alert fatigue makes people ignore pages. | No reminder alerts for long outages yet. |
| `AlertTracker` has no I/O | Every transition is unit-tested without mocks. | Two classes instead of one. |
| SQLite in WAL mode | Zero setup, one file to back up. WAL lets the API read while probes write. | One writer at a time; fine for hundreds of targets, not millions of rows per minute. |
| One shared connection plus a lock | Simplest correct option with `to_thread`. | Serializes DB access; never the bottleneck at this scale. |
| Incidents table written only on DOWN/UP transitions | One row per outage gives start, end, duration and MTTR without scanning raw results. | An outage that's ongoing during a restart stays open until the target recovers. |
| Latency histogram with fixed buckets | Averages hide slow outliers; a histogram lets Prometheus compute p95/p99 across time and across instances. | Percentiles are estimates within a bucket's range. |
| Webhook retries only for temporary errors | A 5xx, 429 or network error may pass; a 400 won't, so retrying it just delays the log. | Retries can delay that target's next probe by a few seconds. |
| No HTTP connection limit (`make_session`) | aiohttp's default cap of 100 made healthy-but-slow targets time out under load (see LOADTEST.md). Concurrency is already bounded by the target count. | Very large target lists need a higher file-descriptor limit. |
| DB writes can fail without stopping alerts | Alerting is the job; history is secondary. | Some rows can be missing after a disk problem. |
| Strict config validation (unknown keys rejected) | Typos fail at startup instead of silently using defaults. | Adding a config option means updating the allowed-keys list. |
| Pinned dependencies plus Dependabot | Reproducible builds; updates arrive as tested PRs. | A weekly PR to review. |
| JSON logs in Docker | Log tools can filter by field instead of regex. | Harder to read by eye; text stays the default locally. |
| Hand-written Prometheus output | Every line is explainable; no extra dependency. | Must follow the escaping rules manually (tested). |
| Secrets from environment only | Webhook URLs are credentials and must not land in git. | One more thing to set when deploying. |
| `timeout_s < interval_s` enforced | Prevents two probes for the same target overlapping. | Rejects some configs that would technically work. |
| Random start offset (jitter) | 50 targets with the same interval don't all fire at the same instant. | First result arrives up to 5 s later. |
| Interval measured from probe start | The cadence stays steady even if a probe takes 4 s. | If a probe takes longer than the interval, the next one starts at once. |
| Alertmanager for Prometheus alerts, posting to the same Discord webhook | Rules alone notify nobody; this is the standard Prometheus delivery path, with grouping, repeats and silences. Webhook URL passed as a Compose secret. | One more container; two alert paths (pulsewatch for targets, Alertmanager for the monitoring stack). |
| Log rotation on every container (3 x 10 MB) | Docker keeps logs forever by default; a full disk would stop SQLite writes. CI enforces it. | Older logs are gone after ~30 MB; ship logs elsewhere if you need history. |
| Strict CSP, JS and CSS in separate files | Defense in depth against XSS on a public page, on top of `textContent`. Set in the app, so it works with or without nginx. | One more route (`/static`). |
| Log only the exception type on webhook failure | The webhook URL is a secret and some errors print it. | Less detail when debugging; the type plus the status code is usually enough. |
| `/healthz` based on last probe time | Answers "who monitors the monitor": if the loop hangs, health goes 503 and Docker or an outside checker notices. | It doesn't detect a broken webhook. |
| Non-root Docker user, hardened systemd unit | Limits damage if the process is ever compromised. | Data dir ownership must be set up. |
| nginx in front, only nginx published | One place for TLS, rate limiting and access rules; the app never faces the internet directly. | One more moving part to configure. |
| Prometheus alert rules as well as pulsewatch's own alerts | pulsewatch alerts on the targets; Prometheus alerts on pulsewatch itself (`PulsewatchUnreachable`), so a dead monitor is noticed. | Two alerting paths to keep consistent. |
| Deploy only after CI passes, with smoke test and verified automatic rollback | A bad commit is caught before or right after it ships, and the previous version comes back without anyone logging in. | Rollback restores code, not data; a bad database migration would need more. |
| Test redeploy.sh with fakes instead of Docker | Runs in a second on every CI run and covers each path (deploy, failed build, failed smoke test). | Doesn't prove Docker itself behaves; the full rehearsal on a test server covers that. |
| `up -d --build` instead of `down` then `up` | Only changed containers restart, so Prometheus and Grafana keep running during a deploy. | pulsewatch itself has a few seconds of downtime while its container is replaced. |

## Failure modes

| What breaks | What happens |
| --- | --- |
| A target hangs | `timeout_s` cuts it off; recorded as `timeout`. |
| DNS fails | Recorded as a failed probe with the error text. |
| Webhook is down | Retried 3 times with backoff on network errors, 5xx and 429; then logged at ERROR and dropped. Monitoring continues. |
| Unexpected exception in a probe loop | Logged with a traceback; that target's loop keeps going. |
| Database locked or disk full | The write fails inside `Monitor._db`: the error is logged, `pulsewatch_db_errors_total` goes up (alert `PulsewatchDatabaseErrors`), and alerts still go out. History has a gap until the disk is fixed. |
| Process gets `SIGTERM` | Tasks are cancelled, the HTTP server stops, the DB closes. Exit 0. |
| Machine reboots | systemd `Restart=on-failure` and Docker `restart: unless-stopped` bring it back. |
| pulsewatch itself hangs | `/healthz` returns 503; Docker marks the container unhealthy. |

## Known limitations and what I'd build next

1. **Alert state is in memory.** After a restart every target starts as `unknown`, so an ongoing outage alerts again and opens a second incident row. Fix: at startup, read the open incidents from SQLite and start those targets as DOWN.
2. **Retries are short-lived.** Alerts are retried for a few seconds, then dropped. A webhook outage longer than that loses the alert. Fix: store pending alerts in SQLite and keep retrying in the background.
3. **Single location.** A network problem on the monitoring box looks like every target being down. Fix: run probes from two regions and only alert when both agree.
4. **No reminders or escalation** for long outages.
5. **No TLS certificate expiry check**, a classic cause of outages. It would be a third probe kind.
6. **Nothing off-box watches the VPS.** If the server dies, every alert path dies with it. Fix: a free external check on `/healthz`.
