import sqlite3

from wifipicker.history import History
from wifipicker.probe import ProbeResult


def _result(ts, ok=True, latency=25.0, *, captive=False, error=""):
    return ProbeResult(ts, ok, latency if ok else None, 2.0 if ok else None,
                       0.0 if ok else 1.0, 100.0 if ok else None, captive, error)


def test_schema_creates_indexes_and_switches_table(tmp_path):
    path = tmp_path / "history.sqlite3"
    h = History(path)
    try:
        indexes = {row[0] for row in h._db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'")}
        assert {"idx_results_network_ts", "idx_results_bssid_ts", "idx_switches_ts"} <= indexes
        columns = [row[1] for row in h._db.execute("PRAGMA table_info(switches)")]
        assert columns == ["id", "ts", "kind", "from_network", "to_network", "from_bssid",
                           "to_bssid", "old_score", "new_quality", "reason"]
        bss_index = [row[2] for row in h._db.execute("PRAGMA index_info(idx_results_bssid_ts)")]
        assert bss_index == ["bssid", "ts"]
    finally:
        h.close()
    again = History(path)
    assert again.counts() == {"results": 0, "switches": 0}
    again.close()


def test_legacy_bssids_are_normalized_for_case_insensitive_queries(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE results (
            id INTEGER PRIMARY KEY, network TEXT NOT NULL, bssid TEXT NOT NULL DEFAULT '',
            ts REAL NOT NULL, ok INTEGER NOT NULL, latency_ms REAL, jitter_ms REAL,
            loss REAL NOT NULL, speed_mbps REAL, captive INTEGER NOT NULL,
            error TEXT NOT NULL DEFAULT ''
        );
        INSERT INTO results (network, bssid, ts, ok, latency_ms, jitter_ms, loss, speed_mbps,
                             captive, error)
        VALUES ('Home', 'AA:BB:CC:DD:EE:01', 100.0, 1, 12.0, 1.0, 0.0, 50.0, 0, ''),
               ('Home', 'aa:bb:cc:dd:ee:02', 90.0, 1, 30.0, 2.0, 0.0, 20.0, 0, '');
    """)
    db.commit()
    db.close()

    h = History(path)
    try:
        rows = h.recent_bss("AA:BB:CC:DD:EE:01")
        assert len(rows) == 1 and rows[0].ts == 100.0 and rows[0].latency_ms == 12.0
        stored = [row[0] for row in h._db.execute("SELECT bssid FROM results ORDER BY ts")]
        assert stored == ["aa:bb:cc:dd:ee:02", "aa:bb:cc:dd:ee:01"]
    finally:
        h.close()


def test_recent_bss_filters_by_bssid_case_insensitively_with_since_and_limit():
    h = History(":memory:")
    try:
        h.add("Home", "AA:BB:CC:DD:EE:01", _result(10, latency=40.0))
        h.add("Home", "aa:bb:cc:dd:ee:01", _result(20, latency=30.0))
        h.add("Home", "aa:bb:cc:dd:ee:02", _result(30, latency=10.0))
        h.add("Home", "aa:bb:cc:dd:ee:01", _result(40, latency=20.0, ok=False, error="timeout"))
        h.add("Home", "aa:bb:cc:dd:ee:01", _result(50, latency=15.0))

        rows = h.recent_bss("AA:BB:CC:DD:EE:01")
        assert [r.ts for r in rows] == [10.0, 20.0, 40.0, 50.0]
        assert rows[-1].latency_ms == 15.0 and rows[-2].ok is False
        assert rows[-2].error == "timeout"
        assert [r.ts for r in h.recent_bss("aa:bb:cc:dd:ee:01", since=20.0)] == [20.0, 40.0, 50.0]
        assert [r.ts for r in h.recent_bss("aa:bb:cc:dd:ee:01", limit=2)] == [40.0, 50.0]
        assert h.last_bss("AA:BB:CC:DD:EE:01").ts == 50.0
        assert h.recent_bss("") == [] and h.last_bss("") is None
        assert h.recent_bss("ff:ff:ff:ff:ff:ff") == []
        assert h.last("Home").ts == 50.0 and h.last("Missing") is None
        assert h.last_tested("Home") == 50.0
    finally:
        h.close()


def test_recent_results_returns_all_networks_newest_first_with_bool_fields():
    h = History(":memory:")
    try:
        h.add("Home", "AA:BB:CC:DD:EE:01", _result(10))
        h.add("Office", "AA:BB:CC:DD:EE:02", _result(20, ok=False, captive=True, error="captive"))
        rows = h.recent_results(limit=10)
        assert [r["ts"] for r in rows] == [20.0, 10.0]
        assert rows[0]["network"] == "Office" and rows[0]["bssid"] == "aa:bb:cc:dd:ee:02"
        assert rows[0]["ok"] is False and rows[0]["captive"] is True and rows[0]["error"] == "captive"
        assert rows[1]["ok"] is True and rows[1]["captive"] is False
        assert [r["ts"] for r in h.recent_results(limit=10, since=15)] == [20.0]
        assert h.recent_results(limit=0) == []
    finally:
        h.close()


def test_switch_history_round_trip_and_pruning():
    h = History(":memory:")
    try:
        h.add("Home", "aa:bb:cc:dd:ee:01", _result(10))
        h.add_switch({
            "ts": 100.0, "kind": "network", "from": "Home", "to": "Office",
            "from_bssid": "AA:BB:CC:DD:EE:01", "to_bssid": "AA:BB:CC:DD:EE:02",
            "old_score": 42.5, "new_quality": 81.0, "why": "connection was bad",
        })
        h.add_switch({
            "ts": 200.0, "kind": "ap_steer", "from_network": "Home", "to_network": "Home",
            "from_bssid": "BB", "to_bssid": "CC", "old_score": None,
            "new_quality": None, "reason": "signal 50% → 80%",
        })
        h.add_switch({"ts": 50.0, "kind": "manual", "from": "Office", "to": "Home"})
        rows = h.recent_switches()
        assert [r["ts"] for r in rows] == [200.0, 100.0, 50.0]
        latest = rows[0]
        assert latest["kind"] == "ap_steer" and latest["from"] == "Home" and latest["to"] == "Home"
        assert latest["from_bssid"] == "bb" and latest["to_bssid"] == "cc"
        assert latest["why"] == "signal 50% → 80%" and latest["old_score"] is None
        assert rows[1]["why"] == "connection was bad" and rows[1]["new_quality"] == 81.0
        assert rows[1]["from_bssid"] == "aa:bb:cc:dd:ee:01"
        assert rows[2]["why"] == ""
        assert [r["ts"] for r in h.recent_switches(since=100.0, limit=1)] == [200.0]
        assert h.counts() == {"results": 1, "switches": 3}

        removed = h.prune(100.0)
        assert removed == 2
        assert h.counts() == {"results": 0, "switches": 2}
        assert [r["ts"] for r in h.recent_switches()] == [200.0, 100.0]
    finally:
        h.close()


def test_close_is_idempotent():
    h = History(":memory:")
    h.close()
    h.close()
    assert h._closed is True


def test_legacy_database_migrates_signal_column_and_keeps_old_rows_readable(tmp_path):
    path = tmp_path / "legacy_no_signal.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE results (
            id INTEGER PRIMARY KEY, network TEXT NOT NULL, bssid TEXT NOT NULL DEFAULT '',
            ts REAL NOT NULL, ok INTEGER NOT NULL, latency_ms REAL, jitter_ms REAL,
            loss REAL NOT NULL, speed_mbps REAL, captive INTEGER NOT NULL,
            error TEXT NOT NULL DEFAULT ''
        );
        INSERT INTO results (network, bssid, ts, ok, latency_ms, jitter_ms, loss, speed_mbps,
                             captive, error)
        VALUES ('Home', 'AA:BB:CC:DD:EE:01', 100.0, 1, 12.0, 1.0, 0.0, 50.0, 0, '');
    """)
    db.commit()
    db.close()

    h = History(path)
    try:
        columns = [row[1] for row in h._db.execute("PRAGMA table_info(results)")]
        assert "signal" in columns
        old = h.recent_results()
        assert len(old) == 1 and old[0]["signal"] is None and old[0]["latency_ms"] == 12.0
        h.add("Home", "aa:bb:cc:dd:ee:01", _result(200, latency=20.0), signal=77)
        rows = h.recent_results()
        assert rows[0]["ts"] == 200.0 and rows[0]["signal"] == 77
        assert rows[1]["ts"] == 100.0 and rows[1]["signal"] is None
    finally:
        h.close()


def test_signal_is_stored_and_returned_with_results():
    h = History(":memory:")
    try:
        h.add("Home", "AA", _result(10), signal=64)
        h.add("Home", "AA", _result(20))
        rows = h.recent_results()
        assert rows[0]["signal"] is None and rows[1]["signal"] == 64
    finally:
        h.close()
