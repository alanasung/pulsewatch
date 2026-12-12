# Load test results

`scripts/loadtest.py` starts a fake local service with N endpoints, points pulsewatch at all of them, and measures what happens. Run it yourself:

```bash
python scripts/loadtest.py --targets 1000 --interval 10 --duration 40 --slow
```

Measured on 2026-12-12 in a cloud Linux container (one process; CPU and memory include the fake service). Every target is probed every 10 s for 40 s.

| Targets | Service response time | Connection limit | Probes | Failed | Schedule lateness (p95) | CPU (one core) | Memory |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 500 | 1–3 s | 100 (aiohttp default) | 1,942 | **352 (18.1%)** | 1 ms | 5.4% | 47 MB |
| 500 | 1–3 s | none (current) | 2,000 | 0 | 1 ms | 5.2% | 48 MB |
| 1,000 | 1–3 s | none (current) | 4,000 | 0 | 1 ms | 9.6% | 55 MB |
| 3,000 | 0.02–0.2 s | none (current) | 12,000 | 0 | 1 ms | 22.6% | 54 MB |

## The bug it found

The first version shared one `aiohttp.ClientSession` with default settings. aiohttp allows 100 open connections per session by default. With 500 targets that each take 1–3 s to answer, about 100 to 150 probes are in flight at once, so the rest queue for a free connection. Time spent queued counts against the probe's `timeout_s`, so **healthy targets were reported as timing out**: 18% of probes failed and hundreds of false DOWN alerts fired.

The fix is in `make_session()` in `pulsewatch/monitor.py`: remove the limit. That's safe because config validation forces `timeout_s < interval_s`, so each target has at most one probe in flight, and concurrency can never exceed the number of targets. A regression test (`test_session_has_no_connection_limit`) keeps it fixed.

## What limits it next

- **File descriptors.** Every open connection uses one. Many Linux systems default to `ulimit -n 1024` per process; Docker's default is much higher. Past roughly 1,000 slow targets on a bare VM, raise `LimitNOFILE=` in the systemd unit.
- **SQLite writes.** At 3,000 targets every 10 s that's 300 inserts a second, each its own transaction. That still fits, but batching inserts would be the next optimization.
- **One event loop, one core.** CPU grows roughly linearly (about 7–8% of a core per 1,000 probes a second here). Beyond a few thousand targets, run several instances, each with a slice of the targets.

## Takeaway

On one core, pulsewatch handles thousands of targets with millisecond-level scheduling accuracy. The real problem was a library default that only shows up under load, which is why load testing matters.
