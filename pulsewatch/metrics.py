"""Render metrics in the Prometheus text exposition format.

Written by hand instead of using prometheus_client so every line is
explainable. Format reference: https://prometheus.io/docs/instrumenting/exposition_formats/
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Histogram bucket upper bounds in ms. Each bucket counts probes that took
# *at most* that long, so counts are cumulative. Prometheus then estimates
# percentiles (p95, p99) from them with histogram_quantile().
LATENCY_BUCKETS_MS = (10, 25, 50, 100, 250, 500, 1000, 2500, 5000)


def _escape(value: str) -> str:
    # Label values must escape backslash, double quote and newline.
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


@dataclass
class Metrics:
    up: dict[str, int] = field(default_factory=dict)  # gauge: 1 up, 0 down
    latency_ms: dict[str, float] = field(default_factory=dict)  # gauge: last latency
    checks_total: dict[tuple[str, str], int] = field(default_factory=dict)  # counter
    alerts_total: dict[str, int] = field(default_factory=dict)  # counter
    # histogram: per target, one count per bucket plus +Inf, and the sum
    latency_buckets: dict[str, list[int]] = field(default_factory=dict)
    latency_sum: dict[str, float] = field(default_factory=dict)
    latency_count: dict[str, int] = field(default_factory=dict)
    db_errors_total: int = 0  # counter: failed database writes

    def observe_latency(self, target: str, latency_ms: float) -> None:
        buckets = self.latency_buckets.setdefault(target, [0] * (len(LATENCY_BUCKETS_MS) + 1))
        for i, bound in enumerate(LATENCY_BUCKETS_MS):
            if latency_ms <= bound:
                buckets[i] += 1
        buckets[-1] += 1  # +Inf counts every observation
        self.latency_sum[target] = self.latency_sum.get(target, 0.0) + latency_ms
        self.latency_count[target] = self.latency_count.get(target, 0) + 1

    def record(self, target: str, ok: bool, latency_ms: float | None) -> None:
        self.up[target] = 1 if ok else 0
        if latency_ms is not None:
            self.latency_ms[target] = latency_ms
            self.observe_latency(target, latency_ms)
        key = (target, "ok" if ok else "fail")
        self.checks_total[key] = self.checks_total.get(key, 0) + 1

    def record_db_error(self) -> None:
        self.db_errors_total += 1

    def record_alert(self, target: str) -> None:
        self.alerts_total[target] = self.alerts_total.get(target, 0) + 1

    def render(self) -> str:
        lines = [
            "# HELP pulsewatch_up 1 if the last probe succeeded, 0 if it failed.",
            "# TYPE pulsewatch_up gauge",
        ]
        for t, v in sorted(self.up.items()):
            lines.append(f'pulsewatch_up{{target="{_escape(t)}"}} {v}')

        lines += [
            "# HELP pulsewatch_latency_ms Latency of the last successful probe.",
            "# TYPE pulsewatch_latency_ms gauge",
        ]
        for t, ms in sorted(self.latency_ms.items()):
            lines.append(f'pulsewatch_latency_ms{{target="{_escape(t)}"}} {ms}')

        lines += [
            "# HELP pulsewatch_probe_latency_ms Latency of successful probes.",
            "# TYPE pulsewatch_probe_latency_ms histogram",
        ]
        for t, buckets in sorted(self.latency_buckets.items()):
            label = _escape(t)
            for bound, count in zip(LATENCY_BUCKETS_MS, buckets, strict=False):
                lines.append(
                    f'pulsewatch_probe_latency_ms_bucket{{target="{label}",le="{bound}"}} {count}'
                )
            lines.append(
                f'pulsewatch_probe_latency_ms_bucket{{target="{label}",le="+Inf"}} {buckets[-1]}'
            )
            total = round(self.latency_sum[t], 3)
            lines.append(f'pulsewatch_probe_latency_ms_sum{{target="{label}"}} {total}')
            lines.append(
                f'pulsewatch_probe_latency_ms_count{{target="{label}"}} {self.latency_count[t]}'
            )

        lines += [
            "# HELP pulsewatch_checks_total Probes run, by result.",
            "# TYPE pulsewatch_checks_total counter",
        ]
        for (t, result), v in sorted(self.checks_total.items()):
            lines.append(f'pulsewatch_checks_total{{target="{_escape(t)}",result="{result}"}} {v}')

        lines += [
            "# HELP pulsewatch_alerts_total Alerts fired (down or recovered).",
            "# TYPE pulsewatch_alerts_total counter",
        ]
        for t, v in sorted(self.alerts_total.items()):
            lines.append(f'pulsewatch_alerts_total{{target="{_escape(t)}"}} {v}')

        lines += [
            "# HELP pulsewatch_db_errors_total Failed database writes.",
            "# TYPE pulsewatch_db_errors_total counter",
            f"pulsewatch_db_errors_total {self.db_errors_total}",
        ]
        return "\n".join(lines) + "\n"
