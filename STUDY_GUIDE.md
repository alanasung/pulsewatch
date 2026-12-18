# Study guide: owning pulsewatch before the interview

The mentor will pick functions at random and ask you to explain them, and will ask whether you used AI. The plan below gets you to the point where you can explain every line, and where a real part of the code is your own work. Everything is in Eastern time; target finish is Feb 1, 2027.

## Weekly plan

| Week of | Do | Done when |
| --- | --- | --- |
| Dec 14 | The repo is already at github.com/alanasung/pulsewatch with CI green. Clone it, run it locally, run the tests. Read `config.py` and `probes.py` with WALKTHROUGH.md sections 1 and 2. Start working through the "Review log" below, one row a day. | It runs on your laptop and you can explain a probe out loud without notes |
| Dec 21 | Read `store.py`, `alerts.py`, `metrics.py`. Open `pulsewatch.db` with `sqlite3` and run the queries by hand. Break things on purpose: set a target to a closed port and watch the alert fire once. | You can draw the alert state machine from memory |
| Dec 28 | Read `monitor.py`, `api.py`, `__main__.py`. Learn the asyncio basics they use: tasks, `await`, `wait_for`, `to_thread`, cancellation. | You can explain what happens, step by step, from `SIGTERM` to exit |
| Jan 4 | **Your feature #1:** survive restarts. At startup, read open incidents from the `incidents` table and start those targets as DOWN, so a restart mid-outage doesn't re-alert or open a duplicate incident (limitation 1 in DESIGN.md). Write it yourself, with a test that restarts a `Monitor` mid-outage. | PR merged into your repo, tests green |
| Jan 11 | Get a cheap VPS and a domain. Run `scripts/setup-vps.sh`, then the prod Compose stack, then add the GitHub secrets so deploys are automatic. Add a Discord webhook. Read WALKTHROUGH.md sections 11 to 13. | `https://your-domain` shows the status page, Grafana works, a push to main deploys itself, and you got a real alert |
| Jan 18 | **Your feature #2:** a TLS certificate-expiry probe (`kind = "tls"`, alert when under 14 days). Update README and DESIGN.md in your own words. | PR merged, CI green |
| Jan 22 to 24 | Practice the runbook: on your VPS, stop a target on purpose and follow RUNBOOK.md from the alert to the incident note. | You've handled one real (fake) incident end to end |
| Jan 25 | Mock walkthroughs: a friend picks random functions and asks the questions in WALKTHROUGH.md. Record one and fix whatever you stumbled on. Final pass on essays. | Two mock sessions done |
| Feb 1 | Submit the application when the summer form opens. | Submitted |

Doing the two features yourself matters: it gives you code you wrote and real stories for "what was hard" and "what would you build next".

## Review log: what changed and what to learn from it

pulsewatch gets a code review every morning, and each fix is added here. These are the kind of "what would you improve?" answers interviewers love, so for each row: read the commit (`git show <commit>`), then explain the problem and the fix out loud in two sentences. The drill has a card for most of them.

| Date | Commit | Problem | Fix | Concept to learn |
| --- | --- | --- | --- | --- |
| Dec 12 | 481b510 | `/status` ran 2 queries per target: 330 ms at 1,000 targets | One `GROUP BY` query each for summaries and MTTR: 150 ms | The N+1 query problem |
| Dec 12 | 481b510 | A full disk made the save fail, and the alert never went out | `Monitor._db` catches write errors, counts them, and alerting carries on | Graceful degradation: protect the most important job first |
| Dec 12 | 481b510 | A typo like `interval = 30` was silently ignored | Unknown keys, bad URLs and ports, and timeout >= interval fail at startup (exit code 2) | Fail fast on bad config |
| Dec 12 | 481b510 | Dependency versions could change between builds | `requirements.lock` with exact pins, plus grouped Dependabot PRs | Reproducible builds; lock files vs version ranges |
| Dec 12 | 481b510 | CI shell lint failed on the deploy step | Marked the intended client-side `$SHA` expansion | How `ssh host "cmd $VAR"` expands variables locally |
| Dec 12 | 29c2100 | One DB error ended the cleanup task forever, with no log until shutdown | `_prune_loop` catches errors and retries next hour | Exceptions in background asyncio tasks are silent until awaited |
| Dec 13 | fd404a7 | A failed webhook could write the secret webhook URL to the logs | Log only the exception type, with a test that the URL never appears | Secrets must never reach logs |
| Dec 13 | fd404a7 | The status page relied on one XSS defense | Strict `Content-Security-Policy` on every response; JS and CSS moved to files | Defense in depth; what CSP blocks |
| Dec 14 | 08ccfa4 | Docker keeps container logs forever, so nginx logs would slowly fill the VPS disk | Shared `logging` block (3 x 10 MB) on every service; CI fails if one is missing | Log rotation; YAML anchors; "disk full" is a top real-world outage cause |
| Dec 15 | 0298190 | If the image build failed, `redeploy.sh` exited with no rollback, leaving the server on the broken commit | Build and smoke-test failures both call one `rollback` function; a test runs the real script with fake Docker | `set -e` pitfalls; testing shell scripts with fakes |
| Dec 16 | 2fbdb31, cc9dc95 | Prometheus evaluated the alert rules but had nowhere to send them, so "pulsewatch is down" alerted nobody | Alertmanager posts firing rules to Discord, URL passed as a Compose secret; CI validates configs with promtool/amtool | Rule evaluation vs alert delivery; test the whole alert path; Compose secrets |
| Dec 17 | 9ffdc3e | The TCP probe timeout covered only the connect; a hung close would freeze that target forever while `/healthz` stayed green | `async with asyncio.timeout()` around connect and close | Every network wait needs a timeout, cleanup included; partial failure hides behind global health checks |
| Dec 17 | 8ef621c | Dependabot PRs were built on the old history, so merging would bring back the removed commits | Closed them and applied the same updates directly | Rewriting history invalidates open branches and PRs |
| Dec 18 | 49cc54c | `/healthz` measured "time since last probe" with the wall clock, which jumps when NTP corrects it | Use `time.monotonic()` for durations | Wall clock vs monotonic clock; why durations must never use `time.time()` |

## How this lines up with the fellowship

Past PE fellows' repos and write-ups show the program's own project is a Flask portfolio site that they deploy step by step: a VPS with nginx and Certbot HTTPS, Gunicorn and a MySQL/MariaDB database, Docker Compose, GitHub Actions that SSH in and run a redeploy script, Bash scripts and curl endpoint tests, and monitoring. pulsewatch already covers most of that stack, and the monitoring is the point of the project. In the essay and interview you can say you built it to practise the skills the track teaches, and that you want the fellowship to learn how this works at Meta's scale.

The main difference is the database: pulsewatch uses SQLite where the fellowship uses MySQL. Be ready to explain why SQLite fits one small process, and when you'd switch.

## Your best interview story

LOADTEST.md describes a real bug found by load testing: a hidden library default (100 connections) made healthy targets look down under load. Before the interview, run the load test yourself with `--connection-limit 100` and without it, so the numbers you quote are ones you saw. "I load-tested it, found false alerts, traced them to a connection pool limit, fixed it and added a regression test" is exactly the kind of story PE interviewers look for.

## Daily habit (20 to 30 minutes)

1. Pick one function.
2. Close the notes. Explain it out loud as if to the mentor.
3. Check against WALKTHROUGH.md and the code. Note anything you got wrong.
4. Change one thing in it (a timeout, a condition) and predict what the tests will do. Run them.

## Answering "Did you use AI?"

Be direct. Past applicants were asked this, and the application warns against AI-written work, so a vague answer is worse than an honest one. Adjust this to what you actually did:

> "Yes. I used Claude to generate the first version of the project. Since then I've spent about seven weeks making it mine. I studied every file until I could explain it, and I deployed and ran it on my own VM. I also wrote two features myself: persisting alert state across restarts and a TLS expiry check. The most useful thing I learned was [your real answer, for example why alerts only fire on state changes]."

Your commit history no longer credits Claude, so your spoken answer is now the main place you disclose it. Say it plainly and early; being caught out later would hurt far more than the AI use itself.

## Linux and PE topics to brush up on

These come up in the fellowship curriculum (based on LFS201) and could come up in conversation:

- Processes and signals: `ps`, `kill`, SIGTERM vs SIGKILL, exit codes
- systemd: units, `systemctl`, `journalctl`, restart policies
- Files and permissions: users, groups, `chmod`, `chown`, why services run as non-root
- Networking: DNS, TCP handshake, ports, `ss -tlnp`, `curl -v`, `dig`
- Debugging a slow or down service: check logs, then resources (`top`, `df -h`, `free -m`), then the network
