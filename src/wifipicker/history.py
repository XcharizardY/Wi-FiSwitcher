"""SQLite store of probe results per network (keyed by saved profile name)."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

from .probe import ProbeResult

_SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY,
    network TEXT NOT NULL,
    bssid TEXT NOT NULL DEFAULT '',
    signal INTEGER,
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
CREATE INDEX IF NOT EXISTS idx_results_bssid_ts ON results(bssid, ts);
CREATE TABLE IF NOT EXISTS switches (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'network',
    from_network TEXT NOT NULL DEFAULT '',
    to_network TEXT NOT NULL DEFAULT '',
    from_bssid TEXT NOT NULL DEFAULT '',
    to_bssid TEXT NOT NULL DEFAULT '',
    old_score REAL,
    new_quality REAL,
    reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_switches_ts ON switches(ts);
"""

_RESULT_COLUMNS = "ts, ok, latency_ms, jitter_ms, loss, speed_mbps, captive, error"


class History:
    def __init__(self, path: str | Path):
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.executescript(_SCHEMA)
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(results)")}
        with self._db:
            if "signal" not in columns:
                # Databases created before signal history was added keep their rows;
                # historical signal is simply shown as unavailable.
                self._db.execute("ALTER TABLE results ADD COLUMN signal INTEGER")
            self._db.execute("UPDATE results SET bssid = lower(bssid) WHERE bssid != lower(bssid)")
        self._lock = threading.Lock()
        self._closed = False

    def add(self, network: str, bssid: str, r: ProbeResult, signal: int | None = None) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO results (network, bssid, signal, ts, ok, latency_ms, jitter_ms, loss,"
                " speed_mbps, captive, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(network), str(bssid or "").lower(), signal, float(r.ts), int(bool(r.ok)),
                 r.latency_ms, r.jitter_ms, float(r.loss), r.speed_mbps, int(bool(r.captive)),
                 str(r.error)[:200]),
            )

    @staticmethod
    def _result(row: tuple[Any, ...]) -> ProbeResult:
        ts, ok, latency, jitter, loss, speed, captive, error = row
        return ProbeResult(ts, bool(ok), latency, jitter, loss, speed, bool(captive), error)

    def recent(self, network: str, since: float = 0.0, limit: int = 500) -> list[ProbeResult]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_RESULT_COLUMNS} FROM results"
                " WHERE network = ? AND ts >= ? ORDER BY ts DESC, id DESC LIMIT ?",
                (network, since, max(0, int(limit))),
            ).fetchall()
        return [self._result(row) for row in reversed(rows)]

    def recent_bss(self, bssid: str, since: float = 0.0, limit: int = 500) -> list[ProbeResult]:
        wanted = str(bssid or "").strip().lower()
        if not wanted:
            return []
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_RESULT_COLUMNS} FROM results"
                " WHERE bssid = ? AND ts >= ? ORDER BY ts DESC, id DESC LIMIT ?",
                (wanted, since, max(0, int(limit))),
            ).fetchall()
        return [self._result(row) for row in reversed(rows)]

    def recent_results(self, limit: int = 200, since: float = 0.0) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, network, bssid, signal, ts, ok, latency_ms, jitter_ms, loss, speed_mbps,"
                " captive, error FROM results WHERE ts >= ? ORDER BY ts DESC, id DESC LIMIT ?",
                (since, max(0, int(limit))),
            ).fetchall()
        keys = ("id", "network", "bssid", "signal", "ts", "ok", "latency_ms", "jitter_ms", "loss",
                "speed_mbps", "captive", "error")
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(zip(keys, row, strict=True))
            item["ok"], item["captive"] = bool(item["ok"]), bool(item["captive"])
            out.append(item)
        return out

    def last_tested(self, network: str) -> float | None:
        with self._lock:
            row = self._db.execute("SELECT MAX(ts) FROM results WHERE network = ?", (network,)).fetchone()
        return row[0] if row else None

    def last(self, network: str) -> ProbeResult | None:
        rows = self.recent(network, limit=1)
        return rows[0] if rows else None

    def last_bss(self, bssid: str) -> ProbeResult | None:
        rows = self.recent_bss(bssid, limit=1)
        return rows[0] if rows else None

    def add_switch(self, event: dict[str, Any]) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO switches (ts, kind, from_network, to_network, from_bssid, to_bssid,"
                " old_score, new_quality, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (float(event.get("ts", 0.0)), str(event.get("kind", "network")),
                 str(event.get("from", event.get("from_network", ""))),
                 str(event.get("to", event.get("to_network", ""))),
                 str(event.get("from_bssid", "")).lower(), str(event.get("to_bssid", "")).lower(),
                 event.get("old_score"), event.get("new_quality"),
                 str(event.get("why", event.get("reason", "")))[:400]),
            )

    def recent_switches(self, limit: int = 100, since: float = 0.0) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, ts, kind, from_network, to_network, from_bssid, to_bssid, old_score,"
                " new_quality, reason FROM switches WHERE ts >= ? ORDER BY ts DESC, id DESC LIMIT ?",
                (since, max(0, int(limit))),
            ).fetchall()
        keys = ("id", "ts", "kind", "from", "to", "from_bssid", "to_bssid", "old_score", "new_quality",
                "why")
        return [dict(zip(keys, row, strict=True)) for row in rows]

    def prune(self, older_than_ts: float) -> int:
        with self._lock, self._db:
            removed = self._db.execute("DELETE FROM results WHERE ts < ?", (older_than_ts,)).rowcount
            removed += self._db.execute("DELETE FROM switches WHERE ts < ?", (older_than_ts,)).rowcount
            return removed

    def counts(self) -> dict[str, int]:
        with self._lock:
            results = self._db.execute("SELECT COUNT(*) FROM results").fetchone()[0]
            switches = self._db.execute("SELECT COUNT(*) FROM switches").fetchone()[0]
        return {"results": int(results), "switches": int(switches)}

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._db.close()
