from pulsewatch.alerts import AlertTracker, State
from pulsewatch.probes import ProbeResult


def ok(name="api"):
    return ProbeResult(name, 0.0, True, 12.0)


def fail(name="api"):
    return ProbeResult(name, 0.0, False, None, "timeout")


def test_needs_threshold_failures_before_alerting():
    t = AlertTracker(failure_threshold=3)
    assert t.observe(fail()) is None
    assert t.observe(fail()) is None
    event = t.observe(fail())
    assert event is not None and event.new_state == State.DOWN


def test_long_outage_alerts_only_once():
    t = AlertTracker(failure_threshold=2)
    events = [t.observe(fail()) for _ in range(50)]
    assert sum(e is not None for e in events) == 1


def test_recovery_alert_after_down():
    t = AlertTracker(failure_threshold=1)
    t.observe(fail())
    event = t.observe(ok())
    assert event is not None and event.new_state == State.UP


def test_flapping_below_threshold_never_alerts():
    t = AlertTracker(failure_threshold=3)
    for _ in range(20):
        assert t.observe(fail()) is None
        assert t.observe(ok()) is None


def test_targets_are_independent():
    t = AlertTracker(failure_threshold=2)
    t.observe(fail("a"))
    t.observe(fail("b"))
    assert t.observe(fail("a")).target == "a"
    assert t.state.get("b", State.UNKNOWN) != State.DOWN


def test_down_event_records_when_outage_started():
    t = AlertTracker(failure_threshold=3)
    for ts in (100.0, 130.0, 160.0):
        event = t.observe(ProbeResult("api", ts, False, None, "timeout"))
    assert event.since == 100.0 and event.at == 160.0


def test_recovery_event_carries_outage_start():
    t = AlertTracker(failure_threshold=1)
    t.observe(ProbeResult("api", 100.0, False, None, "timeout"))
    event = t.observe(ProbeResult("api", 400.0, True, 5.0))
    assert event.since == 100.0 and event.at == 400.0
    assert "5.0 min" in event.message


def test_streak_start_resets_after_success():
    t = AlertTracker(failure_threshold=2)
    t.observe(ProbeResult("api", 100.0, False, None, "x"))
    t.observe(ProbeResult("api", 110.0, True, 1.0))
    t.observe(ProbeResult("api", 200.0, False, None, "x"))
    event = t.observe(ProbeResult("api", 210.0, False, None, "x"))
    assert event.since == 200.0
