from pulsewatch.metrics import Metrics


def test_render_contains_gauges_and_counters():
    m = Metrics()
    m.record("web", True, 42.0)
    m.record("web", False, None)
    m.record_alert("web")
    text = m.render()
    assert 'pulsewatch_up{target="web"} 0' in text
    assert 'pulsewatch_latency_ms{target="web"} 42.0' in text
    assert 'pulsewatch_checks_total{target="web",result="ok"} 1' in text
    assert 'pulsewatch_checks_total{target="web",result="fail"} 1' in text
    assert 'pulsewatch_alerts_total{target="web"} 1' in text
    assert "# TYPE pulsewatch_up gauge" in text


def test_label_values_are_escaped():
    m = Metrics()
    m.record('we"ird', True, 1.0)
    assert 'target="we\\"ird"' in m.render()


def test_latency_histogram_is_cumulative():
    m = Metrics()
    for ms in (5, 40, 40, 3000):
        m.record("web", True, ms)
    text = m.render()
    assert 'pulsewatch_probe_latency_ms_bucket{target="web",le="10"} 1' in text
    assert 'pulsewatch_probe_latency_ms_bucket{target="web",le="50"} 3' in text
    assert 'pulsewatch_probe_latency_ms_bucket{target="web",le="2500"} 3' in text
    assert 'pulsewatch_probe_latency_ms_bucket{target="web",le="5000"} 4' in text
    assert 'pulsewatch_probe_latency_ms_bucket{target="web",le="+Inf"} 4' in text
    assert 'pulsewatch_probe_latency_ms_sum{target="web"} 3085' in text
    assert 'pulsewatch_probe_latency_ms_count{target="web"} 4' in text
    assert "# TYPE pulsewatch_probe_latency_ms histogram" in text


def test_failed_probes_are_not_in_histogram():
    m = Metrics()
    m.record("web", False, None)
    assert "pulsewatch_probe_latency_ms_bucket" not in m.render()
