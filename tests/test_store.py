import time

from pulsewatch.probes import ProbeResult


def test_save_latest_summary(make_store):
    s = make_store()
    now = time.time()
    s.save(ProbeResult("a", now - 20, True, 10.0))
    s.save(ProbeResult("a", now - 10, False, None, "timeout"))
    s.save(ProbeResult("b", now - 5, True, 30.0))

    latest = {r["target"]: r for r in s.latest()}
    assert latest["a"]["ok"] == 0 and latest["a"]["error"] == "timeout"
    assert latest["b"]["latency_ms"] == 30.0

    summ = s.summaries(since_s=3600)["a"]
    assert summ.checks == 2 and summ.uptime_pct == 50.0 and summ.avg_latency_ms == 10.0


def test_prune_removes_only_old_rows(make_store):
    s = make_store()
    now = time.time()
    s.save(ProbeResult("a", now - 10 * 86400, True, 1.0))
    s.save(ProbeResult("a", now, True, 1.0))
    assert s.prune(older_than_s=7 * 86400) == 1
    assert len(s.history("a", since_s=30 * 86400)) == 1


def test_empty_summary_has_no_uptime(make_store):
    s = make_store()
    assert s.summaries(3600) == {}


def test_incident_lifecycle_and_mttr(make_store):
    s = make_store()
    now = time.time()
    s.open_incident("a", now - 600, "timeout")
    s.close_incident("a", now - 300)  # 5-minute outage
    s.open_incident("a", now - 100, "status 500")  # still ongoing

    rows = s.incidents()
    assert [r["reason"] for r in rows] == ["status 500", "timeout"]  # newest first
    assert rows[0]["ended_at"] is None and rows[0]["duration_s"] is None
    assert round(rows[1]["duration_s"]) == 300
    assert s.mean_times_to_recovery(since_s=3600) == {"a": 300.0}  # open one not counted


def test_close_incident_without_open_one_is_harmless(make_store):
    s = make_store()
    s.close_incident("nothing", time.time())
    assert s.incidents() == []
    assert s.mean_times_to_recovery(3600) == {}


def test_summaries_group_by_target(make_store):
    s = make_store()
    now = time.time()
    s.save(ProbeResult("a", now, True, 10.0))
    s.save(ProbeResult("b", now, False, None, "timeout"))
    s.save(ProbeResult("b", now - 7200, True, 5.0))  # outside a 1-hour window
    summ = s.summaries(3600)
    assert summ["a"].uptime_pct == 100.0
    assert summ["b"].checks == 1 and summ["b"].uptime_pct == 0.0
    assert summ["b"].avg_latency_ms is None
