import json
from pathlib import Path

from wifipicker.diagnostics import build_diagnostics, format_diagnostics


def _snapshot():
    return {
        "backend": "wlanapi",
        "mode": "confirm",
        "paused": False,
        "any_pause": False,
        "pause_remaining_s": None,
        "pinned_network": "HomeNet",
        "status": {
            "state": "good", "ssid": "HomeNet", "profile": "Home profile",
            "bssid": "AA:BB:CC:DD:EE:01", "signal": 80, "band": "5 GHz", "channel": "36",
            "quality": 77, "score": 70, "latency_ms": 21.0, "loss": 0.0, "captive": False,
            "width_mhz": 80, "phy": "Wi-Fi 6", "max_rate_mbps": 1200.0,
            "vendor": "Acme", "model": "AP-1", "features": ["802.11k"],
            "channel_utilization": 30, "station_count": 5, "bssid_congestion": 2,
            "note": "HOMENET looks fine; HOMENET, then (officenet). Peer 11:22:33:44:55:66.",
            "password": "hunter2", "key_material": "raw-key", "profile_xml": "<xml>secret</xml>",
        },
        "engine": {
            "bad_streak": 1, "cooldown_left_s": 0.0, "last_switch": 10.0, "undo_available": True,
            "password": "hunter2",
            "last_switch_event": {
                "from": "Home profile", "to": "OfficeNet",
                "from_bssid": "aa:bb:cc:dd:ee:01", "to_bssid": "aa:bb:cc:dd:ee:02",
                "old_score": 20, "new_quality": 90, "why": "HomeNet was bad", "ts": 10.0,
                "kind": "network", "secret": "x",
            },
            "secrets": {"token": "abc"},
        },
        "profiles": [{
            "name": "Home profile", "ssid": "HomeNet", "auth": ["WPA2-Personal"],
            "secure": True, "connection_mode": "Connect automatically",
            "password": "hunter2", "xml": "<WLANProfile>secret</WLANProfile>",
        }],
        "visible": [{
            "ssid": "HomeNet", "auth": "WPA2-Personal", "encryption": "CCMP", "signal": 80,
            "bsses": [{
                "bssid": "aa:bb:cc:dd:ee:01", "signal": 80, "channel": "36", "band": "5 GHz",
                "rssi_dbm": -50, "width_mhz": 80, "phy": "Wi-Fi 6", "max_rate_mbps": 1200.0,
                "vendor": "Acme", "model": "AP-1", "features": ["802.11k"],
                "channel_utilization": 30, "station_count": 5, "bssid_congestion": 2,
                "measured_quality": 77.5, "measured_at": 9.0, "measured_ok": True,
                "extra_secret": "x",
            }],
        }],
        "switches": [{
            "ts": 10.0, "kind": "network", "from": "Home profile", "to": "OfficeNet",
            "from_bssid": "aa:bb:cc:dd:ee:01", "to_bssid": "aa:bb:cc:dd:ee:02",
            "old_score": 20, "new_quality": 90,
            "why": "switched Home profile to OfficeNet", "password": "hunter2",
        }],
        "history": [{
            "ts": 9.0, "network": "OfficeNet", "bssid": "aa:bb:cc:dd:ee:02", "ok": True,
            "latency_ms": 20.0, "jitter_ms": 1.0, "loss": 0.0, "speed_mbps": 50.0,
            "captive": False,
            "error": "HomeNet timeout at aa:bb:cc:dd:ee:02; C:\\Users\\Alice\\diag.txt; "
                     "/home/alice/x; peer 11:22:33:44:55:66",
            "secret": "x",
        }],
        "recommendation": {
            "id": 1, "profile": "Office profile", "ssid": "OfficeNet", "from": "HomeNet",
            "score": 80.0, "current_score": 20.0, "emergency": False,
            "reason": "Better HomeNet at aa:bb:cc:dd:ee:03", "mode": "confirm", "ts": 11.0,
            "created_ts": 11.0, "password": "hunter2",
        },
        "pending_return": {"from": "OfficeNet", "to": "HomeNet", "secret": "x"},
        "decision": {
            "mode": "confirm", "emergency": False, "current_profile": "Home profile",
            "current_score": 20.0, "required_score": 50.0, "bad_streak": 3,
            "candidates": [{
                "profile": "Office profile", "ssid": "OfficeNet", "score": 80.0,
                "status": "eligible", "password": "hunter2",
            }],
            "pending_return": {"from": "OfficeNet", "to": "HomeNet", "secret": "x"},
            "secret": "x",
        },
        "counts": {"results": 1, "switches": 1, "secret": "x"},
        "settle_remaining_s": 0.0,
        "manual_grace_remaining_s": 5.0,
        "secrets": {"password": "hunter2", "key": "raw-key"},
    }


def _keys(value) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(str(key))
            keys |= _keys(item)
    elif isinstance(value, list):
        for item in value:
            keys |= _keys(item)
    return keys


def test_diagnostics_redacts_identifiers_and_paths_by_default():
    report = build_diagnostics(_snapshot())
    text = format_diagnostics(report)
    assert report["redacted"] is True

    keys = _keys(report)
    for forbidden in ("password", "key_material", "profile_xml", "xml", "secret",
                      "secrets", "extra_secret", "token", "key"):
        assert forbidden not in keys
    assert "hunter2" not in text and "raw-key" not in text and "<xml>" not in text

    for identifier in ("HomeNet", "Home profile", "OfficeNet", "Office profile",
                       "aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02", "aa:bb:cc:dd:ee:03",
                       "11:22:33:44:55:66", "Alice", "alice"):
        assert identifier.lower() not in text.lower(), identifier
    assert "<redacted-name-" in text
    assert "<redacted-bssid-" in text
    assert "<redacted-mac>" in text
    assert "C:\\Users\\<redacted-user>\\diag.txt" in report["recent_probe_results"][0]["error"]
    assert "/home/<redacted-user>/x" in report["recent_probe_results"][0]["error"]

    assert report["backend"] == "wlanapi" and report["mode"] == "confirm"
    assert report["counts"] == {"results": 1, "switches": 1}
    assert report["environment"]["platform"]
    assert report["current"]["latency_ms"] == 21.0
    assert report["visible_networks"][0]["bsses"][0]["measured_quality"] == 77.5
    assert report["recent_switches"][0]["ts"] == 10.0
    assert report["recent_probe_results"][0]["network"] == "<redacted-name-3>"
    assert report["recommendation"]["score"] == 80.0
    assert report["decision"]["candidates"][0]["score"] == 80.0
    assert report["pending_return"] == {"from": "<redacted-name-3>", "to": "<redacted-name-1>"}
    note = report["current"]["note"]
    assert note.startswith("<redacted-name-1> looks fine; <redacted-name-1>")
    assert ", then (<redacted-name-3>)." in note and "Peer <redacted-mac>." in note
    json.loads(text)


def test_diagnostics_redacts_actual_home_path():
    home = str(Path.home())
    snapshot = {"status": {"state": "good", "ssid": "SafeNet",
                           "note": f"log at {home}\\logs\\app.log and {home}/x.txt"}}
    report = build_diagnostics(snapshot)
    text = format_diagnostics(report)
    assert home.lower() not in text.lower()
    assert "<redacted-home>" in report["current"]["note"]
    assert report["current"]["ssid"].startswith("<redacted-name-")


def test_include_identifiers_opt_in_is_explicit_but_still_whitelists():
    snapshot = _snapshot()
    report = build_diagnostics(snapshot, include_identifiers=True)
    assert report["redacted"] is False
    assert report["current"]["ssid"] == "HomeNet"
    assert report["current"]["profile"] == "Home profile"
    assert report["current"]["bssid"] == "AA:BB:CC:DD:EE:01"
    assert report["profiles"][0]["name"] == "Home profile"
    assert report["visible_networks"][0]["ssid"] == "HomeNet"
    assert report["recent_probe_results"][0]["network"] == "OfficeNet"
    assert report["current"]["note"].startswith("HOMENET looks fine")
    assert "C:\\Users\\Alice\\diag.txt" in report["recent_probe_results"][0]["error"]
    keys = _keys(report)
    for forbidden in ("password", "key_material", "profile_xml", "xml", "secret",
                      "secrets", "extra_secret", "token", "key"):
        assert forbidden not in keys
    text = format_diagnostics(report)
    assert "hunter2" not in text and "raw-key" not in text and "<xml>" not in text


def test_format_diagnostics_is_stable_json():
    report = build_diagnostics({"status": {"ssid": "HomeNet", "quality": 50}}, include_identifiers=True)
    text = format_diagnostics(report)
    assert text == json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, default=str)
    assert json.loads(text) == report


def test_empty_snapshot_produces_valid_redacted_report():
    report = build_diagnostics({})
    assert report["redacted"] is True
    assert report["current"] == {} and report["profiles"] == []
    assert report["recent_switches"] == [] and report["recent_probe_results"] == []
    assert report["counts"] is None
    assert json.loads(format_diagnostics(report))["backend"] is None
