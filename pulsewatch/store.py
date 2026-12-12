"""SQLite storage for probe results.

sqlite3 is blocking, so the async code calls these methods through
asyncio.to_thread(). One connection is shared and guarded by a lock;
for a single small process that is simpler than a connection pool.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any

from .probes import ProbeResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    target      TEXT    NOT NULL,
    ts          REAL    NOT NULL,
    ok          INTEGER NOT NULL,
    latency_ms  REAL,
    error       TEXT,
    attempts    INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_results_target_ts ON results (target, ts);

-- One row per outage. ended_at stays NULL while the outage is ongoing.
CREATE TABLE IF NOT EXISTS incidents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    target      TEXT    NOT NULL,
    started_at  REAL    NOT NULL,
    ended_at    REAL,
    reason      TEXT
);
CREATE INDEX IF NOT EXISTS idx_incidents_started ON incidents (started_at);
"""


@dataclass(frozen=True)
class Summary:
    target: str
    checks: int
    up_checks: int
    avg_latency_ms: float | None

    @property
    def uptime_pct(self) -> float | None:
        return None if self.checks == 0 else round(100 * self.up_checks / self.checks, 2)


class Store:
    def __init__(self, path: str):
        # check_same_thread=False because to_thread() may use different threads;
        # the lock below makes that safe.
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            # WAL lets readers (the API) run while the writer (probes) writes.
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)

    def save(self, r: ProbeResult) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO results (target, ts, ok, latency_ms, error, attempts)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (r.target, r.ts, int(r.ok), r.latency_ms, r.error, r.attempts),
            )

    def latest(self) -> list[dict[str, Any]]:
        """Most recent result for every target."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT r.* FROM results r
                JOIN (SELECT target, MAX(ts) AS ts FROM results GROUP BY target) m
                  ON r.target = m.target AND r.ts = m.ts
                ORDER BY r.target
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def history(self, target: str, since_s: float, limit: int = 1000) -> list[dict[str, Any]]:
        cutoff = time.time() - since_s
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM results WHERE target = ? AND ts >= ? ORDER BY ts DESC LIMIT ?",
                (target, cutoff, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def summary(self, target: str, since_s: float) -> Summary:
        cutoff = time.time() - since_s
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS checks, COALESCE(SUM(ok), 0) AS up_checks,"
                " AVG(latency_ms) AS avg_latency FROM results WHERE target = ? AND ts >= ?",
                (target, cutoff),
            ).fetchone()
        avg = None if row["avg_latency"] is None else round(row["avg_latency"], 2)
        return Summary(target, row["checks"], row["up_checks"], avg)

    def open_incident(self, target: str, started_at: float, reason: str | None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO incidents (target, started_at, reason) VALUES (?, ?, ?)",
                (target, started_at, reason),
            )

    def close_incident(self, target: str, ended_at: float) -> None:
        """Close the target's open incident, if there is one."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE incidents SET ended_at = ? WHERE target = ? AND ended_at IS NULL",
                (ended_at, target),
            )

    def incidents(self, limit: int = 50) -> list[dict[str, Any]]:
        """Newest first. duration_s is NULL for incidents still open."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT *, ended_at - started_at AS duration_s FROM incidents"
                " ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def mean_time_to_recovery(self, target: str, since_s: float) -> float | None:
        """Average length in seconds of closed outages that started in the window."""
        cutoff = time.time() - since_s
        with self._lock:
            row = self._conn.execute(
                "SELECT AVG(ended_at - started_at) AS mttr FROM incidents"
                " WHERE target = ? AND ended_at IS NOT NULL AND started_at >= ?",
                (target, cutoff),
            ).fetchone()
        return None if row["mttr"] is None else round(row["mttr"], 1)

    def prune(self, older_than_s: float) -> int:
        """Delete old rows so the database doesn't grow forever. Returns rows deleted."""
        cutoff = time.time() - older_than_s
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM results WHERE ts < ?", (cutoff,))
        return cur.rowcount

    def close(self) -> None:
        with self._lock:
            self._conn.close()
