# Code walkthrough notes

Study notes for explaining pulsewatch line by line. Read each file next to its section here. For each one, you should be able to say what it does in one sentence, trace its main function out loud, and answer the questions at the end.

**The 2-minute overview to open with:**
"pulsewatch is an uptime monitor. You give it a list of HTTP or TCP endpoints. For each one it runs a loop on its own asyncio task: probe, save the result to SQLite, update an alert state machine, maybe send a webhook alert, then sleep until the next interval. An aiohttp server on the same event loop serves status, history, Prometheus metrics and a health check for the monitor itself. It's deployed as a Docker Compose stack behind nginx with HTTPS, Prometheus and Grafana, and every green CI run on main deploys itself to my VPS, smoke-tests, and rolls back if something's wrong. The parts I thought hardest about were avoiding alert noise, making sure one bad target can't break the others, and making deploys safe."

---

## 1. `config.py`: load and validate config

**One sentence:** reads the TOML file into frozen dataclasses and refuses to start if anything is wrong.

- `tomllib` is in the standard library since Python 3.11, so no YAML dependency. It needs the file opened in binary mode (`"rb"`).
- `Target` and `Settings` are `@dataclass(frozen=True)`: config can't be changed by accident while running.
- `_build_target` checks per-kind fields: HTTP needs `url`, TCP needs `host` and `port`.
- `timeout_s < interval_s` is enforced so two probes for the same target never overlap.
- The webhook URL comes from the env var `PULSEWATCH_WEBHOOK_URL`, never the file, because a webhook URL is a credential and config files end up in git.
- Duplicate names are rejected because the name is the key in the database, metrics and alert state.
- **Unknown keys are rejected** (`_check_keys`). Without that, a typo like `interval = 10` is silently ignored and the 30 s default is used, which is a confusing bug to chase.
- Also checked: `timeout_s > 0`, URL starts with `http://` or `https://`, TCP port 1 to 65535, `retention_days >= 1`.
- `parse_config` wraps `_parse` and turns `ValueError`/`TypeError` (e.g. `interval_s = "ten"`) into `ConfigError`, so a bad value exits with code 2 and a clear message instead of a traceback.

**Likely questions**
- *Why validate at startup?* Fail fast. A typo should stop deployment with a clear error (exit code 2), not crash a probe loop hours later.
- *Why frozen dataclasses instead of dicts?* Typos in attribute names fail immediately, editors autocomplete, and nothing mutates config at runtime.

## 2. `probes.py`: check one target once

**One sentence:** runs an HTTP or TCP check with a timeout and retries, and always returns a `ProbeResult`, never raises.

- `_http_once`: GET with `ClientTimeout(total=timeout_s)`. Healthy means the status equals `expect_status`. Redirects are followed.
- `_tcp_once`: the whole thing runs inside `async with asyncio.timeout(target.timeout_s)`: connect, then close politely (`close()` + `wait_closed()`). Healthy means the handshake finished. The timeout used to cover only the connect, so a close that never completed could freeze that target's loop forever, and `/healthz` wouldn't notice because other targets kept ticking. Rule of thumb: every network wait needs a timeout, including the cleanup.
- `probe()`: the loop runs `retries + 1` times. Between failures it sleeps `0.5 × 2^attempt` (0.5 s, 1 s, 2 s): exponential backoff.
- `except Exception` catches everything and turns it into an error string with `_describe`. A timeout becomes the word `"timeout"`; anything else becomes `ExceptionType: message`.
- `time.time()` records *when* (wall clock, for storage). `time.perf_counter()` measures *how long* (monotonic and high-resolution, so it can't jump if the system clock changes).
- Latency is for the successful attempt only, not including earlier failed attempts.

**Likely questions**
- *Why catch broad `Exception`? Isn't that bad practice?* Usually yes. Here a probe's whole job is to turn any failure into data. If it raised, the error would have to be handled in the loop anyway. `asyncio.CancelledError` is a `BaseException`, not an `Exception`, so shutdown still works.
- *Why retries and also a failure threshold?* Different time scales. Retries fix a dropped packet within seconds. The threshold confirms a real outage across minutes.
- *Why exponential backoff?* If the target is overloaded, hammering it at a fixed rate makes things worse.
- *Is a TCP connect enough to call a service healthy?* No: it only proves something is listening. That's why HTTP checks the status code. A deeper check would hit a `/health` endpoint that tests the service's own dependencies.

## 3. `store.py`: SQLite storage

**One sentence:** saves every probe result and answers "latest", "history" and "24 h summary" queries.

- One table, `results`, with an index on `(target, ts)` because every query filters by target and time.
- `PRAGMA journal_mode=WAL`: readers don't block the writer and vice versa.
- `check_same_thread=False` plus a `threading.Lock`: `asyncio.to_thread` may run calls on different threads, so access is serialized by the lock.
- `with self._lock, self._conn:` takes the lock, and the connection context manager commits the transaction (or rolls back on error).
- `latest()` uses a subquery: find `MAX(ts)` per target, then join back to get the full row.
- `summaries()` returns every target's 24 h stats in **one** `GROUP BY target` query. `SUM(ok)` counts successes because `ok` is stored as 0/1. It used to be one query per target; with 1,000 targets that made `/status` take ~330 ms, and the grouped version takes ~150 ms.
- `prune()` deletes rows older than the retention window so the file doesn't grow forever.
- Every query uses `?` placeholders, never string formatting, which prevents SQL injection.
- **`incidents` table:** one row per outage. `open_incident` inserts with `ended_at` NULL; `close_incident` updates the open row for that target. `ended_at - started_at AS duration_s` is computed in SQL, and is NULL for open incidents because any arithmetic with NULL gives NULL.
- `mean_times_to_recovery` = average duration of *closed* incidents per target, also one grouped query. MTTR is one of the standard reliability numbers (with MTBF, mean time between failures).

**Likely questions**
- *Why SQLite, not Postgres?* Zero setup and one file. One writer is fine at this scale. I'd switch if several monitor instances had to share data.
- *Why `to_thread`?* `sqlite3` is blocking. Calling it directly in a coroutine would freeze the event loop, and every probe and API request with it.
- *What happens with two targets that have the same max timestamp?* The join is per target, so different targets don't collide. The same target can't have two probes at the same instant.

## 4. `alerts.py`: when to alert, and sending it

**One sentence:** a small state machine decides when a target changes between UP and DOWN; a separate class sends the webhook.

- States: `UNKNOWN → UP`, `UP → DOWN` after N failures in a row, `DOWN → UP` on the first success.
- `observe()` returns an `AlertEvent` only on a *transition*, so one outage means one DOWN alert and one recovery alert.
- On success the failure counter resets to 0. That's why a flapping target that never fails N times in a row never alerts (tested).
- `State(StrEnum)` means states serialize to JSON as plain strings like `"down"`.
- `first_failure_ts.setdefault(name, result.ts)` stores the time of the *first* failure in a streak (`setdefault` only sets it if it's missing). Every `AlertEvent` carries `since` (outage start) and `at` (this probe), which is how incidents get accurate start times even though the alert fires a few probes later.
- `WebhookNotifier.send` always logs the alert first, then POSTs `{"content": ..., "text": ...}`. Discord reads `content`, Slack reads `text`.
- `_post_once` returns two booleans: delivered, and worth retrying. Network errors, 5xx and 429 are worth retrying; other 4xx mean the request itself is wrong, so it stops. Backoff is 1 s, then 2 s. After the last attempt it logs `giving up` and returns; a broken webhook never stops monitoring.
- On an exception it logs only the exception *type*. Some aiohttp errors include the full URL in their message, and a Slack/Discord webhook URL is a secret: anyone who has it can post to your channel. Logs get shipped and shared, so secrets must never reach them (`test_failure_log_does_not_leak_the_secret_webhook_url`).

**Likely questions**
- *Why separate the tracker from the notifier?* The decision logic has no network or clock, so every transition is tested with plain function calls, no mocks.
- *What if pulsewatch restarts during an outage?* State is in memory, so it starts as UNKNOWN and alerts again. Known limitation; the fix is persisting state in SQLite.
- *What's alert fatigue?* When people get so many alerts they start ignoring them. Transition-only alerts and the threshold are both there to prevent it.
- *Why not retry a 400?* The same request will get the same 400. Retrying only wastes time. 429 is the exception: it means "slow down", so waiting and retrying is the right move.
- *What if the disk fills up?* Writes fail, `_db()` logs them and bumps a counter, and alerts keep going out. Prometheus fires `PulsewatchDatabaseErrors`, and the runbook says to check `df -h`.
- *Why does the incident start at the first failure, not when the alert fired?* Because that's when users started being affected. Using the alert time would make every outage look `threshold × interval` shorter than it was.

## 5. `metrics.py`: Prometheus output

**One sentence:** keeps counters and gauges in dicts and renders them in Prometheus text format.

- **Gauge** = a value that goes up and down (is it up, last latency). **Counter** = only goes up (checks run, alerts fired). Prometheus computes rates from counters with `rate()`.
- `checks_total` is keyed by `(target, result)` so it becomes two labelled series per target.
- `_escape` follows the format rules: backslash, double quote and newline must be escaped inside label values.
- Output is sorted so it's stable and easy to diff.
- **Histogram** `pulsewatch_probe_latency_ms`: buckets at 10, 25, 50 ... 5000 ms plus `+Inf`. Buckets are **cumulative**: a 40 ms probe increments the 50, 100, 250 ... and +Inf buckets, because each bucket means "at most this long". `_sum` and `_count` give the average. Only successful probes are observed, since a failed probe has no meaningful latency.
- In Prometheus, `histogram_quantile(0.95, sum by (target, le) (rate(..._bucket[5m])))` estimates p95 over the last 5 minutes.

**Likely questions**
- *Why not the `prometheus_client` library?* That would be the normal choice in a bigger project. Here it's ~60 lines, no dependency, and I can explain every line.
- *How would you alert from Prometheus instead?* An alert rule such as `pulsewatch_up == 0` held `for: 2m`.
- *Why p95 instead of average latency?* An average hides the slow requests: 95 fast ones and 5 ten-second ones average out to "fine". p95 says "5% of checks were slower than this", which is what users feel.
- *How did you pick the buckets?* Roughly doubling, covering normal web latency (tens of ms) up to the 5 s default timeout. Percentile estimates are only as precise as the buckets around them.

## 6. `monitor.py`: the scheduler

**One sentence:** starts one asyncio task per target that loops forever probing, saving, alerting and sleeping.

- `run_once`: probe → update `last_tick` → save → record metrics → `tracker.observe` → if there's an event, open or close an incident, then send the alert.
- Every database write goes through `_db()`, which runs it in a thread and **catches any failure**, logs it, and counts it in `pulsewatch_db_errors_total`. A full disk must not stop alerts: losing a history row is much less bad than missing an outage. Tested by making `save` raise and checking the alert still goes out.
- `_loop`: first sleeps a random 0 to 5 s (**jitter**) so targets don't all fire together. Then it loops: it measures how long the probe took and sleeps `interval - elapsed` so the cadence stays steady.
- `time.monotonic()` is used for durations because it never goes backwards.
- The `try/except` with `log.exception` around `run_once` means a bug while handling one result logs a traceback but doesn't kill that target's loop.
- `_prune_loop` deletes old data hourly. It catches its own errors: an uncaught exception would end the task silently (nobody awaits it until shutdown) and the database would grow forever.
- `stop()` cancels every task and `gather(..., return_exceptions=True)` waits until they've all actually finished.

- `make_session()` builds the one shared `aiohttp.ClientSession` with `TCPConnector(limit=0)`. The load test showed aiohttp's default limit of 100 connections caused false timeouts (LOADTEST.md); the docstring explains why removing it is safe.

**Likely questions**
- *Tell me about a bug you found.* This one: load testing with 500 slow targets gave 18% false failures. I traced it to aiohttp's 100-connection default; queued requests were eating the timeout. Removing the limit is safe because each target has at most one probe in flight. Added a regression test, and the failure rate went to 0%.
- *Why not threads?* Probes spend almost all their time waiting on the network. asyncio runs hundreds of waits on one thread with less memory and no locking between probes.
- *What if one target is very slow?* Each target has its own task, so others aren't delayed. Its own timeout caps how long it can take.
- *What does `log.exception` give you over `log.error`?* The full traceback.

## 7. `api.py`: HTTP endpoints

**One sentence:** an aiohttp app that serves status, history, metrics and a self health check.

- `web.AppKey` is aiohttp's typed way of storing the `Monitor` on the app so handlers can reach it.
- `/healthz` returns 503 if no probe has finished within `3 × shortest interval + 30 s`. This is "who monitors the monitor": Docker's `HEALTHCHECK` calls it.
- `/status` merges config (every target, even ones not checked yet) with `latest()`, the 24 h `summaries()` and 7-day `mean_times_to_recovery()` (three queries total, whatever the number of targets).
- `/incidents?limit=` returns outages newest first, with `limit` checked to be 1 to 500 so one request can't dump the whole table. `/status` also includes `mttr_7d_s` per target.
- `/targets/{name}/history` validates input: unknown target → 404; `hours` not a number or outside 0 to 720 → 400. `raise ... from None` hides the internal `ValueError` from the traceback.

**Likely questions**
- *Why `time.monotonic()` for the age and not `time.time()`?* The wall clock can jump when NTP corrects it. A jump forward would make a healthy monitor return 503 (and fail a deploy's smoke test); a jump back would hide a real hang. Monotonic time only moves forward at a steady rate, so use it for measuring durations and `time.time()` only for timestamps you store or show.
- *Why is healthz based on time since last probe and not just "return 200"?* A process can be running but stuck. Returning 200 unconditionally only proves the web server works.
- *Is the API authenticated?* No. It binds to `127.0.0.1` by default. To expose it, I'd put it behind a reverse proxy with auth or on a private network.

## 8. `__main__.py`: startup and shutdown

**One sentence:** parses args, loads config, starts the API and the monitor, and waits for SIGTERM or Ctrl-C to shut down cleanly.

- `loop.add_signal_handler(SIGTERM, stop.set)`: systemd and Docker stop services with SIGTERM. Instead of dying mid-write, we set an event, cancel the tasks, stop the server and close the DB.
- One shared `aiohttp.ClientSession` for all probes reuses connections, which is faster and the documented way to use aiohttp.
- `ConfigError` → exit code 2, so a deploy script or systemd can tell "bad config" from a crash.
- `--log-format json` switches to `logs.JsonFormatter`: one JSON object per line with `ts` (UTC, ISO 8601), `level`, `logger`, `msg`, and `exc` for tracebacks. Docker uses it so logs can be filtered with `jq` or a log platform.

## 9. Deployment files

- **requirements.lock** pins exact versions of every runtime dependency, so a build next month installs exactly what was tested. Dependabot (`.github/dependabot.yml`) opens weekly PRs to update them, and CI tests each one.
- **Dockerfile:** slim base image pinned to a patch version; dependencies installed from the lock file in their own layer (cached until the lock changes, so code-only rebuilds are fast); non-root user (uid 10001); `/data` created and owned by that user before switching to it; `HEALTHCHECK` calls `/healthz` with only the standard library, since `curl` isn't in slim images.
- **docker-compose.yml:** `restart: unless-stopped`, config mounted read-only, data in a named volume so it survives rebuilds.
- **Log rotation:** the `x-logging: &logging` block at the top is a YAML anchor; each service says `logging: *logging` to reuse it. Docker keeps container logs forever by default, so without this nginx access logs would slowly fill a small VPS disk. CI fails if any service is missing it (`docker compose config` + `jq`). The systemd version doesn't need this: journald rotates on its own.
- **deploy/pulsewatch.service:** `Restart=on-failure`, `EnvironmentFile` for the webhook secret, and hardening: `ProtectSystem=strict` (filesystem read-only), `StateDirectory` (gives it one writable dir), `NoNewPrivileges`, `PrivateTmp`.
- **CI:** lint, format check and tests on Python 3.11 to 3.13, then a Docker build.

## 10. The status page (`pulsewatch/static/`)

**One sentence:** a static HTML page whose JavaScript (`app.js`) fetches `/status` every 10 seconds and redraws a table.

- `index.html` is served by the `index` handler with `web.FileResponse`; `app.js` and `app.css` come from the `/static` route.
- Uses `textContent`, never `innerHTML`, for anything from the API, so a target name like `<script>` can't inject code (XSS).
- Second layer of XSS defense: every response carries `Content-Security-Policy: default-src 'self'`, so the browser refuses inline scripts and scripts from other sites. That's why the JS and CSS live in separate files instead of inside the HTML. `_add_security_headers` uses the `on_response_prepare` signal so error pages and files get the headers too. Also sent: `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`.
- `fetch("status")` is a relative URL, so the page works at `/` locally and behind nginx without changes.
- The incidents table calls `/incidents?limit=10` and shows "ongoing" in red for open ones.

*Why no React?* It's one table. A framework would add a build step and hundreds of dependencies for no gain.

## 11. nginx (`deploy/nginx/`)

**One sentence:** the only container exposed to the internet; it terminates HTTPS and forwards requests to pulsewatch or Grafana.

- `upstream pulsewatch { server pulsewatch:8080; }`: Docker's internal DNS resolves the service name `pulsewatch` to the container.
- `location = /metrics { deny all; }`: the exact-match `=` wins over `/`, so metrics return 403 from outside while Prometheus still reads them on the internal network.
- `limit_req_zone ... rate=10r/s` and `limit_req ... burst=20 nodelay`: each IP gets 10 requests a second, with short bursts of 20 allowed, which protects the API from a runaway script.
- `proxy_set_header X-Forwarded-For` / `X-Real-IP`: without these the app would see every request as coming from nginx.
- `proxy_connect_timeout 5s` and `proxy_read_timeout 10s`: if the app hangs, nginx gives up and returns 504 instead of holding connections open.
- **Prod version:** the `jonasal/nginx-certbot` image (the same one MLH PE fellows use) reads the `ssl_certificate` paths, gets a Let's Encrypt certificate, renews it, and redirects port 80 to 443. `Strict-Transport-Security` tells browsers to always use HTTPS.

**Likely questions**
- *What's a reverse proxy, and why use one?* A server that receives requests and forwards them to backends. It gives one place for TLS, rate limits and access control, and the app never faces the internet directly.
- *What happens if pulsewatch is down?* nginx returns 502 Bad Gateway; the `nginx-proxy` target in pulsewatch's own config and Prometheus's `PulsewatchUnreachable` rule would both notice.

## 12. Prometheus, Alertmanager and Grafana (`deploy/prometheus/`, `deploy/alertmanager/`, `deploy/grafana/`)

**One sentence:** Prometheus pulls `/metrics` every 15 seconds and evaluates alert rules, Alertmanager sends the firing ones to Discord, and Grafana draws dashboards from Prometheus.

- **Pull model:** Prometheus scrapes targets; the app doesn't push. If a scrape fails, Prometheus records `up{job="pulsewatch"} = 0`, which is how `PulsewatchUnreachable` works.
- `for: 2m` on a rule: the condition must hold for 2 minutes before firing, the same anti-flapping idea as `failure_threshold`.
- `TargetSlow` fires when p95 latency stays over 2 s for 10 minutes: slow is a problem before it's an outage.
- Every rule has a `runbook` annotation pointing at its section in RUNBOOK.md, so whoever gets paged knows the first steps.
- `TargetFlapping` uses `increase(...[15m]) > 5 and on (target) pulsewatch_up == 1`: lots of failures while still up means flaky, not down.
- `rate(pulsewatch_checks_total{result="fail"}[5m]) * 60` = failed checks per minute. You `rate()` a counter, never graph the raw counter.
- **Prometheus decides, Alertmanager delivers.** Prometheus only evaluates rules; the `alerting:` block in `prometheus.yml` sends firing alerts to Alertmanager, which groups them (`group_by: [alertname, target]`), waits 30 s so related alerts arrive together, repeats every 4 h while still firing, and posts to Discord, including a "resolved" message. Before Dec 16 this block was missing, so every rule fired into the void: a good example of "test the alert path, not just the rule".
- The webhook URL reaches Alertmanager as a **Compose secret** (`secrets: alert_webhook: environment: PULSEWATCH_WEBHOOK_URL`), mounted as `/run/secrets/alert_webhook` and read with `webhook_url_file`. It never appears in a config file or in `docker inspect`'s environment. Compose refuses to start if that variable is *unset* (empty is fine), which is why the quick start copies `.env.example` to `.env` first and CI sets it to `""`. That exact failure broke CI the first time: a nice small "what went wrong" story.
- CI runs `promtool check config` and `amtool check-config`, so a typo in either config fails the build instead of the deploy.
- Grafana is **provisioned** from files (data source and dashboard JSON), so a fresh server gets the same dashboard with no clicking. That's configuration as code.
- `GF_SERVER_SERVE_FROM_SUB_PATH` lets Grafana live at `/grafana/` behind nginx.

**Likely questions**
- *Why does pulsewatch alert and Prometheus alert too?* They watch different things. pulsewatch watches the targets; Prometheus watches pulsewatch. A monitor that can only report on others can't tell you when it has died.
- *How do you know an alert would actually reach you?* I ran the real Alertmanager against a fake Discord server and injected an alert with its API: the message arrived. On the VPS, test it for real with `dc exec alertmanager amtool alert add test severity=warning --alertmanager.url=http://localhost:9093`.
- *What if the whole VPS dies?* Then nothing on it can alert, Alertmanager included. Point a free external checker (for example Healthchecks.io or UptimeRobot) at `https://your-domain/healthz`. That's the last layer of "who watches the watcher".
- *Gauge vs counter vs histogram?* Gauge goes up and down; counter only goes up; a histogram buckets observations so you can compute percentiles. Latency should really be a histogram so you can graph p95; that's a good "what would you improve" answer.

## 13. Deploy pipeline (`.github/workflows/`, `scripts/`)

**One sentence:** every push runs CI; a green run on `main` triggers a deploy over SSH that pulls, rebuilds, smoke-tests and rolls back on failure.

- `ci.yml` jobs: `test` (ruff + pytest on 3 Python versions), `shell` (shellcheck), `stack` (checks every service rotates its logs, then brings up the real Compose stack and runs `smoke-test.sh` against it).
- `deploy.yml` triggers on `workflow_run` of `ci` with `conclusion == 'success'`, so a failing test can never deploy. `concurrency: deploy` stops two deploys racing each other.
- SSH setup uses `ssh-keyscan` to record the server's host key instead of `StrictHostKeyChecking no`, which would accept any server, including an impostor.
- `redeploy.sh`: `set -euo pipefail` (stop on any error, on unset variables, and on failures inside pipes). It saves the current commit, deploys the new one, runs the smoke test, and if either the build or the smoke test fails, calls `rollback`, which: prints only the ERROR lines and tracebacks from the failed version, resets to the saved commit, rebuilds, and **smoke-tests the rollback too**. It exits 1 either way, so the GitHub Actions run goes red and you get notified.
- `COMPOSE` and `SMOKE_URL` can be overridden from `.env`. That's how the pipeline was rehearsed against a simulated server: a good change shipped, and a deliberately broken one (`/status` raising an exception) was caught by the smoke test and rolled back automatically, with the site serving the previous version again about a minute later.
- `smoke-test.sh` waits for `/healthz`, then checks the status page, `/status` JSON, that `/metrics` is blocked, and Grafana. It's the same script in CI and in production.
- `setup-vps.sh`: installs Docker, `ufw` firewall allowing only 22, 80 and 443, and a non-root `deploy` user in the `docker` group.

**Likely questions**
- *What does `set -euo pipefail` do?* `-e` exits on any failed command, `-u` errors on unset variables, `-o pipefail` makes a pipeline fail if any command in it fails, not just the last.
- *Why roll back automatically?* At 3 a.m. nobody is watching the deploy. Mean time to recovery matters more than never failing.
- *How do you know the rollback works?* It's tested: I pushed a broken commit on purpose in a rehearsal, watched the smoke test fail and the previous version come back, and the script now smoke-tests the rollback itself and shouts if that fails too.
- *Why `if ! $COMPOSE up` instead of just running it?* A `set -e` trap: a failed build used to exit the script on the spot, with no rollback. The checkout stayed on the broken commit while the old containers kept running, so the next deploy would have saved the broken commit as "previous". `tests/test_redeploy.py` runs the real script against a throwaway git repo with a fake `docker compose` that fails on purpose, and checks the checkout ends up back on the good commit.
- *What can the rollback not fix?* Data. If a deploy changed the database schema, rolling back code wouldn't undo it.
- *Anything surprising when you ran the stack?* On startup, the `nginx-proxy` target's first probe fails because nginx waits for pulsewatch to be healthy before it starts. It never alerts because one failure is below the threshold, which is a nice real example of why the threshold exists.
- *Isn't the `deploy` user in the `docker` group basically root?* Yes, the docker group is root-equivalent. It's a trade-off for simplicity; a stricter setup would allow only the specific commands via `sudo` rules.

## 14. RUNBOOK.md

**One sentence:** what to do, step by step, when each alert fires.

It starts with the same first two minutes every time: is it real, and is *everything* down (which points at the monitor's own box, not the targets). Then a section per alert, with an error-to-cause table for `TargetDown`, and a short post-incident template.

*Why write a runbook for a hobby project?* Production engineers are on call. A runbook turns a 3 a.m. page into a checklist, and lets someone who didn't build the system handle it. Writing one also shows which alerts you can't act on, and those alerts shouldn't exist.

## 15. Quality checks and the load test

- **`mypy --strict`** in CI: every function has type hints, and mypy proves things like `target.url` can't be `None` where it's used (the `assert` in `_http_once` documents the guarantee from config validation).
- **Coverage** is enforced at 85% (currently ~98%). `__main__.py` is excluded from the number because it runs in a subprocess in `test_main.py`, which coverage doesn't measure by default; it's tested, just not counted.
- **`scripts/loadtest.py`** creates N fake endpoints in-process, runs the real `Monitor` against them, and reads results back from SQLite to compute failures, schedule lateness (how late each probe was versus its interval), CPU (`time.process_time`) and peak memory (`resource.getrusage`). Results and the bug it found are in LOADTEST.md.

*Why measure "lateness" and not just throughput?* A monitor that probes every 10 s on paper but drifts to 14 s under load would quietly detect outages later. Lateness shows whether the schedule held.

## 16. Tests

- `test_alerts.py`: every state transition, including "50 failures = 1 alert", flapping, and outage start times.
- `test_webhook.py`: a real local server returning 500, 503, 429 and 400 on purpose, to prove what is and isn't retried.
- `test_monitor.py`: a full outage against a closed port: first failure (no incident), second failure (incident opened), port opens (incident closed).
- `test_logs.py`: the JSON formatter, including tracebacks.
- `test_main.py`: runs the real program as a subprocess, waits for a probe result over HTTP, sends `SIGTERM` and checks exit code 0 plus the "shutting down" log line; and checks a bad config exits with code 2.
- `conftest.py`: a `make_store` fixture that closes every database after the test. The suite runs with warnings as errors, so a leaked connection fails the test.
- `test_probes.py`: real sockets on localhost: a 200 server, a 500 server, an open and a closed TCP port, and a non-routable address for timeouts.
- `test_store.py`, `test_metrics.py`, `test_config.py`, `test_api.py`: the rest, using `tmp_path` for throwaway databases.
- `scripts/smoke-test.sh`: the end-to-end check of the whole deployed stack, run in CI and after every deploy.

*Why real sockets instead of mocks?* Mocks only prove the code calls what I think it calls. Real sockets prove it handles real refused connections and timeouts.
