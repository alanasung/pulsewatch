# Runbook

What to do when an alert fires. Each section matches an alert name in `deploy/prometheus/rules.yml` (delivered to Discord by Alertmanager) or a pulsewatch webhook alert. Commands assume you're on the VPS in `~/pulsewatch`, with `alias dc='docker compose -f docker-compose.prod.yml'`.

**First 2 minutes, every time:**

1. Is it real? Open the status page and Grafana. Check if more than one target is down.
2. If **every** target is down at once, suspect the monitoring box or its network first, not the targets. Go to [Everything is down](#everything-is-down).
3. Write down the time you started looking. It goes in the incident notes.

---

## TargetDown

A target has failed `failure_threshold` checks in a row (pulsewatch alert), or `pulsewatch_up == 0` for 2 minutes (Prometheus alert).

1. Read the error on the status page or with `curl -s localhost/status | jq '.[] | select(.state=="down")'`.
2. Match the error:

| Error | Likely cause | Check |
| --- | --- | --- |
| `timeout` | Target overloaded, or a firewall dropping packets | `curl -v --max-time 10 <url>` from the VPS and from your laptop |
| `ClientConnectorDNSError` | DNS record missing or expired domain | `dig <host>`; check the registrar |
| `ConnectionRefusedError` | Service process isn't running, or wrong port | On the target: `systemctl status <svc>`, `ss -tlnp` |
| `status 5xx` | Target app is erroring | The target's own logs |
| `CertificateError` | TLS certificate expired or misconfigured | `curl -vI https://<host>` and read the expiry date |

3. If it fails from the VPS but works from your laptop, the problem is between the VPS and the target (network or a firewall). Check other targets on the same host.
4. When it recovers, pulsewatch sends a recovery alert and closes the incident. Its duration shows on the status page and in `GET /incidents`.

## PulsewatchUnreachable

Prometheus can't scrape `pulsewatch:8080/metrics`. pulsewatch itself may be dead, so **no target alerts will fire while this is active.**

1. `dc ps`: is the `pulsewatch` container up and `(healthy)`?
2. `dc logs --tail=100 pulsewatch`: look for `config error` or tracebacks. With JSON logs, `dc logs pulsewatch | jq 'select(.level=="ERROR")'` (strip the container-name prefix first, or use `--no-log-prefix`).
3. `dc restart pulsewatch`, then `scripts/smoke-test.sh https://$DOMAIN`.
4. If it crashed after a deploy, roll back: `git reset --hard <previous commit>` and `dc up -d --build`. (`redeploy.sh` does this automatically when the smoke test fails right after a deploy.)
5. Check disk space: `df -h`. A full disk stops SQLite writes.

## TargetFlapping

More than 5 failed checks in 15 minutes but the target keeps coming back. Not an outage yet, but often the warning before one.

1. Graph failures and latency for the target in Grafana over the last few hours. Does it line up with a time of day (backups, cron jobs, traffic peaks)?
2. If the failures are all `timeout`, the target might be near its limit. Raise it with the target's owner.
3. If the target is known to be slow, raise that target's `timeout_s` or `retries` in config rather than ignoring the alert.

## TargetSlow

p95 latency over 2 seconds for 10 minutes. Users will notice before anything is "down".

1. Compare with the "p95 latency" panel: did it jump at a deploy time, or climb gradually?
2. Check whether all targets slowed down together. If so, the VPS itself may be overloaded: `top`, `free -m`, `docker stats`.
3. Otherwise it's the target. Hand it to the target's owner with the graph.

## PulsewatchDatabaseErrors

pulsewatch couldn't write to SQLite. Probing and alerts keep working, but results and incidents aren't saved, so the status page and `/incidents` go stale.

1. `df -h`: a full disk is the usual cause. See what is using it with `docker system df` and `sudo du -sh /var/lib/docker/containers/*`. Container logs are capped at 30 MB per service, so big usage there means rotation was removed. Free space, or lower `retention_days` in config.
2. `dc logs pulsewatch | grep "database write failed"` shows the exception.
3. `database is locked` means something else has the DB file open (for example a long-running `sqlite3` session you left open). Close it.

## Everything is down

1. From the VPS: `curl -sI https://example.com` and `dig example.com`. If these fail, the VPS has lost network or DNS.
2. Check the VPS provider's status page.
3. Check `docker stats` and `df -h` on the VPS.
4. This is why a second monitoring location would help (see DESIGN.md, limitation 3).

## Webhook alerts stopped arriving

pulsewatch retries a failed webhook 3 times (1 s, 2 s apart) on network errors, 5xx and 429, then logs `giving up on alert`.

1. `dc logs pulsewatch | grep -i webhook`
2. `400` or `404` usually means the webhook was deleted or the URL in `.env` is wrong. Create a new one, update `.env`, then `dc up -d pulsewatch`.

## Silencing an alert during planned work

Before a planned restart or maintenance, silence the noise instead of ignoring it:
`dc exec alertmanager amtool silence add alertname=TargetDown target=<name> --duration=1h --comment="planned maintenance" --alertmanager.url=http://localhost:9093`.
List silences with `amtool silence query`, remove one early with `amtool silence expire <id>`. Silences survive restarts (stored in the `alertmanager-data` volume).

## After any incident

Write a short note (date, duration from `/incidents`, cause, fix, what would have caught it sooner). If the answer to the last question is "an alert we don't have", add the alert.
