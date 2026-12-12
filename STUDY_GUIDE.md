# Study guide: owning pulsewatch before the interview

The mentor will pick functions at random and ask you to explain them, and will ask whether you used AI. The plan below gets you to the point where you can explain every line, and where a real part of the code is your own work. Everything is in Eastern time; target finish is Feb 1, 2027.

## Weekly plan

| Week of | Do | Done when |
| --- | --- | --- |
| Dec 14 | Create a public GitHub repo, push this code in one commit (message: "Initial version, generated with Claude"). Run it locally. Read `config.py` and `probes.py` with WALKTHROUGH.md sections 1 and 2. | It runs on your laptop and you can explain a probe out loud without notes |
| Dec 21 | Read `store.py`, `alerts.py`, `metrics.py`. Open `pulsewatch.db` with `sqlite3` and run the queries by hand. Break things on purpose: set a target to a closed port and watch the alert fire once. | You can draw the alert state machine from memory |
| Dec 28 | Read `monitor.py`, `api.py`, `__main__.py`. Learn the asyncio basics they use: tasks, `await`, `wait_for`, `to_thread`, cancellation. | You can explain what happens, step by step, from `SIGTERM` to exit |
| Jan 4 | **Your feature #1:** survive restarts. At startup, read open incidents from the `incidents` table and start those targets as DOWN, so a restart mid-outage doesn't re-alert or open a duplicate incident (limitation 1 in DESIGN.md). Write it yourself, with a test that restarts a `Monitor` mid-outage. | PR merged into your repo, tests green |
| Jan 11 | Get a cheap VPS and a domain. Run `scripts/setup-vps.sh`, then the prod Compose stack, then add the GitHub secrets so deploys are automatic. Add a Discord webhook. Read WALKTHROUGH.md sections 11 to 13. | `https://your-domain` shows the status page, Grafana works, a push to main deploys itself, and you got a real alert |
| Jan 18 | **Your feature #2:** a TLS certificate-expiry probe (`kind = "tls"`, alert when under 14 days). Update README and DESIGN.md in your own words. | PR merged, CI green |
| Jan 22 to 24 | Practice the runbook: on your VPS, stop a target on purpose and follow RUNBOOK.md from the alert to the incident note. | You've handled one real (fake) incident end to end |
| Jan 25 | Mock walkthroughs: a friend picks random functions and asks the questions in WALKTHROUGH.md. Record one and fix whatever you stumbled on. Final pass on essays. | Two mock sessions done |
| Feb 1 | Submit the application when the summer form opens. | Submitted |

Doing the two features yourself matters: it gives you code you wrote and real stories for "what was hard" and "what would you build next".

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

> "Yes. I used Claude to generate the first version of the project, and I say so in the first commit. Since then I've spent about seven weeks making it mine. I studied every file until I could explain it, and I deployed and ran it on my own VM. I also wrote two features myself: persisting alert state across restarts and a TLS expiry check. The most useful thing I learned was [your real answer, for example why alerts only fire on state changes]."

Also add a short line to the README, such as "The initial version was generated with Claude; later features and deployment are my own." That way the repo and your answer match.

## Linux and PE topics to brush up on

These come up in the fellowship curriculum (based on LFS201) and could come up in conversation:

- Processes and signals: `ps`, `kill`, SIGTERM vs SIGKILL, exit codes
- systemd: units, `systemctl`, `journalctl`, restart policies
- Files and permissions: users, groups, `chmod`, `chown`, why services run as non-root
- Networking: DNS, TCP handshake, ports, `ss -tlnp`, `curl -v`, `dig`
- Debugging a slow or down service: check logs, then resources (`top`, `df -h`, `free -m`), then the network
