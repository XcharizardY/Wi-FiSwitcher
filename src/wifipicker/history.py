"""SQLite store of probe results per network (keyed by saved profile name)."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from .probe import ProbeResult

_SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY,
    network TEXT NOT NULL,
    bssid TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    ok INTEGER NOT NULL,
    latency_ms REAL,
    jitter_ms REAL,
    loss REAL NOT NULL,
    speed_mbps REAL,
    captive INTEGER NOT NULL,
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_results_network_ts ON results(network, ts);
"""


class History:
    def __init__(self, path: str | Path):
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()

    def add(self, network: str, bssid: str, r: ProbeResult) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO results (network, bssid, ts, ok, latency_ms, jitter_ms, loss, speed_mbps, captive, error)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (network, bssid, r.ts, int(r.ok), r.latency_ms, r.jitter_ms, r.loss, r.speed_mbps,
                 int(r.captive), r.error[:200]),
            )

    def recent(self, network: str, since: float = 0.0, limit: int = 500) -> list[ProbeResult]:
        with self._lock:
            rows = self._db.execute(
                "SELECT ts, ok, latency_ms, jitter_ms, loss, speed_mbps, captive, error FROM results"
                " WHERE network = ? AND ts >= ? ORDER BY ts DESC LIMIT ?",
                (network, since, limit),
            ).fetchall()
        return [ProbeResult(ts, bool(ok), lat, jit, loss, spd, bool(cap), err)
                for ts, ok, lat, jit, loss, spd, cap, err in reversed(rows)]

    def last_tested(self, network: str) -> float | None:
        with self._lock:
            row = self._db.execute("SELECT MAX(ts) FROM results WHERE network = ?", (network,)).fetchone()
        return row[0] if row else None

    def last(self, network: str) -> ProbeResult | None:
        rows = self.recent(network, limit=1)
        return rows[0] if rows else None

    def prune(self, older_than_ts: float) -> int:
        with self._lock, self._db:
            return self._db.execute("DELETE FROM results WHERE ts < ?", (older_than_ts,)).rowcount

    def close(self) -> None:
        with self._lock:
            self._db.close()
