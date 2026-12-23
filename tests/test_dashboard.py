import json

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication

from wifipicker.config import Config
from wifipicker.dashboard import (
    DashboardWindow,
    HistoryChart,
    format_ap_parts,
    format_status_detail,
    format_status_heading,
    format_switch_event,
    render_decision,
)

TS = 1700000000


def _full_snapshot():
    return {
        "ts": TS, "mode": "confirm", "paused": False, "pinned_network": "Cafe",
        "temp_pause_until": TS + 90, "pause_remaining_s": 90, "any_pause": True,
        "backend": "wlanapi",
        "status": {
            "state": "good", "ssid": "HomeNet", "profile": "Home",
            "bssid": "aa:bb:cc:dd:ee:01", "signal": 80, "quality": 77, "score": 72,
            "latency_ms": 18.2, "loss": 0.01, "captive": False,
            "note": "Current network is fine; steered to a stronger AP",
            "band": "5 GHz", "channel": "36", "rssi_dbm": -55,
            "rx_rate_mbps": 866.7, "tx_rate_mbps": 780.0, "width_mhz": 80,
            "phy": "Wi-Fi 6", "max_rate_mbps": 1201.0, "vendor": "Acme", "model": "AP-1",
            "features": ("802.11k", "802.11r"), "channel_utilization": 30,
            "station_count": 5, "bssid_congestion": 3,
        },
        "profiles": [
            {"name": "Home", "ssid": "HomeNet", "auth": ["WPA2-Personal"], "secure": True,
             "connection_mode": "auto"},
            {"name": "Office", "ssid": "OfficeNet", "auth": ["WPA2-Personal"], "secure": True,
             "connection_mode": "auto"},
        ],
        "visible": [
            {"ssid": "HomeNet", "auth": "WPA2-Personal", "signal": 80, "bsses": [
                {"bssid": "aa:bb:cc:dd:ee:01", "signal": 80, "band": "5 GHz", "channel": "36",
                 "rssi_dbm": -55, "width_mhz": 80, "phy": "Wi-Fi 6", "max_rate_mbps": 1201.0,
                 "vendor": "Acme", "model": "AP-1", "features": ["802.11k", "802.11r"],
                 "channel_utilization": 30, "station_count": 5, "bssid_congestion": 7,
                 "auth": "WPA2-Personal",
                 "measured_quality": 77.0, "measured_at": TS, "measured_ok": True},
                {"bssid": "aa:bb:cc:dd:ee:02", "signal": 60, "band": "5 GHz", "channel": "36",
                 "rssi_dbm": -70, "measured_quality": 0.0, "measured_at": TS - 10,
                 "measured_ok": False},
            ]},
            {"ssid": "OfficeNet", "auth": "WPA2-Personal", "signal": 70, "bsses": [
                {"bssid": "bb:bb:bb:bb:bb:01", "signal": 70, "band": "5 GHz", "channel": "36",
                 "rssi_dbm": -62, "width_mhz": 80, "phy": "Wi-Fi 6",
                 "max_rate_mbps": 1200.0, "measured_quality": None},
            ]},
            {"ssid": "", "auth": "Open", "signal": 35, "bsses": [
                {"bssid": "cc:cc:cc:cc:cc:01", "signal": 35, "band": "2.4 GHz", "channel": "6",
                 "rssi_dbm": -85, "measured_quality": 12.0, "measured_ok": True},
            ]},
        ],
        "history": [
            {"ts": TS - 5, "network": "HomeNet", "bssid": "aa:bb:cc:dd:ee:01", "signal": 80,
             "ok": True, "latency_ms": 18.2, "jitter_ms": 1.5, "loss": 0.01, "speed_mbps": 92.4,
             "captive": False, "error": None},
            {"ts": TS - 15, "network": "OfficeNet", "bssid": "bb:bb:bb:bb:bb:01", "signal": None,
             "ok": False, "latency_ms": None, "jitter_ms": None, "loss": None, "speed_mbps": None,
             "captive": False, "error": "timeout"},
        ],
        "switches": [
            {"ts": TS - 3, "kind": "ap_steer", "from": "Home", "to": "Home",
             "from_bssid": "aa:bb:cc:dd:ee:01", "to_bssid": "aa:bb:cc:dd:ee:02",
             "old_score": 50, "new_quality": 77.2, "why": "stronger measured quality"},
            {"ts": TS - 20, "kind": "weird", "from": "Home", "to": "Office",
             "from_bssid": "", "to_bssid": "", "old_score": None, "new_quality": None,
             "why": ""},
        ],
        "recommendation": {
            "id": "rec-1", "profile": "Office", "ssid": "OfficeNet", "from": "HomeNet",
            "reason": "Better measured score", "score": 85.0, "current_score": 42.0,
            "emergency": False, "mode": "confirm",
        },
        "pending_return": {"from": "Office", "to": "Home"},
        "decision": {
            "mode": "confirm", "current_profile": "Home", "current_score": 42.0,
            "required_score": 72.0, "emergency": False, "bad_streak": 2,
            "bad_checks_needed": 3, "decision": "Better network found",
            "outcome": "Confirm switch: better score", "target": "Office",
            "candidates": [
                {"profile": "Office", "ssid": "OfficeNet", "score": 85.0, "status": "eligible"},
                {"profile": "Cafe", "ssid": "CafeNet", "score": None, "status": "not tested yet"},
            ],
        },
        "engine": {
            "undo_available": True,
            "last_switch_event": {"from": "Home", "to": "Office", "new_quality": 81.0,
                                  "ts": TS - 60},
        },
        "counts": {"results": 2, "switches": 2},
    }


def test_overview_and_event_formatting_helpers():
    assert format_status_heading({"ssid": "HomeNet"}) == "HomeNet"
    assert format_status_heading({"state": "paused"}) == "Paused"
    assert format_status_heading({"state": "error"}) == "Wi-Fi error"
    assert format_status_heading({"state": "disconnected"}) == "Not connected"
    assert format_status_heading({"state": "weird"}) == "Weird"
    assert format_status_heading({}) == "Not connected"
    assert format_status_detail({}) == ""
    assert format_status_detail({"state": "disconnected"}) == ""
    assert format_status_detail({
        "ssid": "HomeNet", "state": "settling", "signal": None, "quality": 0, "score": 0,
        "latency_ms": None,
    }) == ("Connected · Settling · Signal ?% · Measured quality 0 · Score 0 · Latency —")

    parts = format_ap_parts({
        "bssid": "aa", "band": "2.4 GHz", "rssi_dbm": 0, "tx_rate_mbps": 100.0,
        "width_mhz": 20, "model": "M1", "channel_utilization": 0, "station_count": 0,
        "bssid_congestion": 0,
    })
    assert parts == [
        "AP aa", "2.4 GHz", "0 dBm", "Link tx 100.0 Mbps", "width 20 MHz", "M1",
        "advertised channel utilization 0%", "stations 0", "congestion 0 visible BSSIDs",
    ]
    assert format_ap_parts({"channel": "6"}) == ["ch 6"]
    assert format_ap_parts({}) == []

    assert "Home → Office (quality 88)" in format_switch_event(
        {"from": "Home", "to": "Office", "new_quality": 88, "ts": TS})
    old = format_switch_event({"from": "Home", "to": "Office", "old_score": 42,
                               "new_quality": None, "ts": TS})
    assert old.endswith("Home → Office (old score 42)")
    assert format_switch_event({"ts": "bad", "from": "A", "to": "B", "new_quality": 88}) \
        == "Last switch —: A → B (quality 88)"
    empty = format_switch_event({})
    assert empty.endswith(": ? → ? (old score 0)")


def test_render_decision_explains_mode_current_candidates_holds_and_pending():
    assert render_decision({}) == "No decision recorded yet."
    decision = {
        "mode": "automatic", "current_profile": "Home", "current_score": 30,
        "required_score": 60, "emergency": True, "bad_streak": 3, "bad_checks_needed": 3,
        "decision": "Switch now", "outcome": "Switched to Office", "target": "Office",
        "block": "system busy", "pinned": True, "paused": True, "pause_remaining_s": 95,
        "in_grace": True, "manual_grace_left_s": 1500, "cooldown_left_s": 45,
        "candidates": [
            {"profile": "Home", "ssid": "Home", "score": None, "status": "saved"},
            {"profile": "Office", "ssid": "OfficeNet", "score": 84.25, "status": "eligible"},
        ],
    }
    lines = render_decision(decision, {"from": "Office", "to": "Home"}).splitlines()
    assert lines == [
        "Mode: automatic",
        "Current: Home (score 30.0, needed 60.0)",
        "Emergency: connection is down or captive",
        "Bad checks in a row: 3/3",
        "Decision: Switch now",
        "Outcome: Switched to Office",
        "Target: Office",
        "Held: system busy; pinned-network guard active; paused (95s left); "
        "manual network choice (1500s left); switch cooldown 45s",
        "Candidates:",
        "  • Home: untested — saved",
        "  • Office (OfficeNet): score 84.2 — eligible",
        "Pending return: Home (currently on Office)",
    ]
    assert render_decision({"decision": "Same", "outcome": "Same", "paused": True,
                            "in_grace": True}) == (
        "Decision: Same\nHeld: paused; manual network choice")
    assert render_decision({"current_profile": "Home"}) == (
        "Current: Home\nCandidates: none evaluated")


def test_dashboard_renders_snapshot_tables_and_events(qapp):
    window = DashboardWindow(Config(), "wlanapi")
    window.show()
    try:
        titles = [window.tabs.tabText(i) for i in range(window.tabs.count())]
        assert titles == ["Overview", "Available networks", "Individual access points",
                          "Network performance history", "Switching history", "Diagnostics",
                          "Settings"]
        assert window.tabs.accessibleName() == "WifiPicker sections"
        assert window.mode_combo.accessibleName() == "Operating mode"
        assert window.pin_combo.accessibleName() == "Pinned network"
        assert window.pause_check.accessibleName() == "Pause all automatic checks and switching"
        assert window.confirm_button.accessibleName()
        assert window.check_button.accessibleName() == "Check connection now"

        snap = _full_snapshot()
        window.update_snapshot(snap)
        qapp.processEvents()

        assert window.heading.text() == "HomeNet"
        detail = window.detail.text()
        for expected in ("Connected · Good", "Signal 80%", "Measured quality 77", "Score 72",
                         "Latency 18 ms", "Loss 1%", "AP aa:bb:cc:dd:ee:01",
                         "5 GHz ch 36", "-55 dBm", "Link rx 866.7 / tx 780.0 Mbps",
                         "width 80 MHz", "Wi-Fi 6", "max theoretical 1201.0 Mbps",
                         "Acme AP-1", "features 802.11k/802.11r",
                         "advertised channel utilization 30%", "stations 5",
                         "congestion 3 visible BSSIDs"):
            assert expected in detail, expected
        assert window.detail.toolTip().startswith("AP aa:bb:cc:dd:ee:01")
        assert window.note.text() == snap["status"]["note"]

        assert window.mode_combo.currentData() == "confirm"
        assert window.pin_combo.currentData() == "Cafe"
        assert window.pin_combo.currentText() == "Cafe (not currently saved)"
        assert window.pause_check.isChecked() is False
        assert window.pause_status.text() == "Temporarily paused: 1 min 30 s remaining"
        assert window.undo_button.isEnabled() is True
        assert window.last.text() == format_switch_event(
            snap["engine"]["last_switch_event"])

        assert not window.recommendation_box.isHidden()
        assert window.recommendation_box.title() == "Switch recommendation"
        assert window.recommendation_label.text() == (
            "Recommended switch: OfficeNet (profile Office)\n"
            "Better measured score\n"
            "Score 85.0 vs current 42.0 on HomeNet")
        explanation = window.explanation.toPlainText()
        assert "Current: Home (score 42.0, needed 72.0)" in explanation
        assert "Pending return: Home (currently on Office)" in explanation
        assert "• Office (OfficeNet): score 85.0 — eligible" in explanation
        assert "• Cafe (CafeNet): untested — not tested yet" in explanation

        assert window.networks_table.rowCount() == 3
        assert window.networks_table.item(0, 0).text() == "HomeNet"
        assert window.networks_table.item(0, 2).text() == "Home"
        assert window.networks_table.item(0, 3).text() == "80%"
        assert window.networks_table.item(0, 4).text() == "2"
        assert window.networks_table.item(1, 0).text() == "OfficeNet"
        assert window.networks_table.item(2, 0).text() == "<hidden>"
        assert window.networks_table.item(2, 2).text() == "not saved"
        assert window.network_connect_button.isEnabled() is True

        assert window.aps_table.rowCount() == 4
        rows = {}
        for row in range(window.aps_table.rowCount()):
            bssid = window.aps_table.item(row, 1).text()
            rows[bssid] = [window.aps_table.item(row, col).text()
                           for col in range(window.aps_table.columnCount())]
        first = rows["aa:bb:cc:dd:ee:01"]
        assert first[0] == "HomeNet" and first[2] == "80%" and first[3] == "5 GHz"
        assert first[4] == "36" and first[5] == "80 MHz" and first[6] == "Wi-Fi 6"
        assert first[7] == "1201.0 Mbps" and first[8] == "Acme AP-1"
        assert first[9] == "802.11k/802.11r" and first[10] == "30%"
        assert first[11] == "5" and first[12] == "7" and first[13] == "77"
        assert first[14] == "Home" and first[15] == "WPA2-Personal"
        assert window.aps_table.horizontalHeaderItem(15).text() == "AP security"
        second = rows["aa:bb:cc:dd:ee:02"]
        assert second[12] == "3" and second[13] == "0 (failed)" and second[5] == "—"
        office = rows["bb:bb:bb:bb:bb:01"]
        assert office[12] == "3" and office[13] == "—" and office[14] == "Office"
        hidden = rows["cc:cc:cc:cc:cc:01"]
        assert hidden[0] == "<hidden>" and hidden[12] == "1"
        assert hidden[13] == "12" and hidden[14] == "not saved"
        assert window.ap_connect_button.isEnabled() is True

        assert window.performance_table.rowCount() == 2
        assert window.performance_table.columnCount() == 11
        perf0 = [window.performance_table.item(0, c).text() for c in range(11)]
        assert perf0[1:5] == ["HomeNet", "aa:bb:cc:dd:ee:01", "OK", "18.2"]
        assert perf0[5:11] == ["1.5", "1%", "80%", "92.4", "No", ""]
        perf1 = [window.performance_table.item(1, c).text() for c in range(11)]
        assert perf1[3] == "Failed" and perf1[4] == "—" and perf1[5] == "—"
        assert perf1[6] == "—" and perf1[7] == "—" and perf1[8] == "—"
        assert perf1[9] == "No" and perf1[10] == "timeout"

        assert window.switches_table.rowCount() == 2
        switch0 = [window.switches_table.item(0, c).text() for c in range(9)]
        assert switch0[1] == "AP steer" and switch0[2] == "Home" and switch0[3] == "Home"
        assert switch0[4] == "aa:bb:cc:dd:ee:01" and switch0[5] == "aa:bb:cc:dd:ee:02"
        assert switch0[6] == "50" and switch0[7] == "77.2"
        assert switch0[8] == "stronger measured quality"
        switch1 = [window.switches_table.item(1, c).text() for c in range(9)]
        assert switch1[1] == "weird" and switch1[6] == "—" and switch1[7] == "—"
        assert switch1[8] == ""
    finally:
        window.close()


def test_dashboard_controls_emit_signals_for_mode_pin_pause_connect_and_settings(qapp):
    cfg = Config()
    window = DashboardWindow(cfg, "netsh")
    window.show()
    events = {"mode": [], "pin": [], "pause": [], "temp": [], "connect": [], "confirm": [],
              "dismiss": [], "check": [], "undo": [], "networks": [], "saved": []}
    window.modeChanged.connect(events["mode"].append)
    window.pinChanged.connect(events["pin"].append)
    window.pauseChanged.connect(events["pause"].append)
    window.temporaryPauseRequested.connect(events["temp"].append)
    window.connectRequested.connect(lambda p, b: events["connect"].append((p, b)))
    window.confirmRequested.connect(events["confirm"].append)
    window.dismissRequested.connect(lambda: events["dismiss"].append(1))
    window.checkRequested.connect(lambda: events["check"].append(1))
    window.undoRequested.connect(lambda: events["undo"].append(1))
    window.networksRequested.connect(lambda: events["networks"].append(1))
    window.settingsSaved.connect(lambda: events["saved"].append(1))
    try:
        snap = {
            "mode": "automatic", "pinned_network": "", "paused": False, "backend": "netsh",
            "status": {"state": "good", "ssid": "HomeNet", "signal": 70, "quality": 70,
                       "score": 70, "latency_ms": 20.0, "note": "ok"},
            "profiles": [{"name": "Home", "ssid": "HomeNet"},
                         {"name": "Office", "ssid": "OfficeNet"}],
            "visible": [{"ssid": "HomeNet", "auth": "WPA2-Personal", "signal": 70, "bsses": [
                {"bssid": "aa:bb:cc:dd:ee:01", "signal": 70, "band": "5 GHz",
                 "channel": "36"},
            ]}],
            "history": [], "switches": [], "recommendation": None,
            "decision": {}, "pending_return": None, "engine": {"undo_available": False},
        }
        window.update_snapshot(snap)
        qapp.processEvents()

        window.check_button.click()
        assert events["check"] == [1]
        window.undo_button.setEnabled(True)
        window.undo_button.click()
        assert events["undo"] == [1]
        assert window.recommendation_box.isHidden()
        assert window.confirm_button.isEnabled() is False
        assert window.dismiss_button.isEnabled() is False
        window.update_snapshot(dict(snap, recommendation={
            "id": "rec-1", "profile": "Office", "ssid": "OfficeNet", "from": "HomeNet",
            "reason": "Better measured score", "score": 85.0, "current_score": 70.0,
            "emergency": False,
        }))
        assert not window.recommendation_box.isHidden()
        assert window.confirm_button.isEnabled() is True
        assert window.dismiss_button.isEnabled() is True
        window.confirm_button.click()
        assert events["confirm"] == ["Office"]
        window.dismiss_button.click()
        assert events["dismiss"] == [1]

        window.mode_combo.setCurrentIndex(window.mode_combo.findData("manual"))
        assert events["mode"] == ["manual"]
        window.pin_combo.setCurrentIndex(window.pin_combo.findData("Office"))
        assert events["pin"] == ["Office"]

        window.pause_check.setChecked(True)
        window.pause_check.setChecked(False)
        assert events["pause"] == [True, False]
        window.pause_15_button.click()
        window.pause_60_button.click()
        window.temp_minutes.setValue(12)
        window.pause_custom_button.click()
        window.resume_button.click()
        assert events["temp"] == [900.0, 3600.0, 720.0, 0.0]

        window.network_connect_button.click()
        assert events["connect"] == [("Home", "")]
        window.network_pin_button.click()
        assert events["pin"][-1] == "Home"

        assert window.ap_connect_button.isEnabled() is False
        assert "native Windows Wi-Fi backend" in window.ap_connect_button.toolTip()

        snap_native = dict(snap, backend="wlanapi")
        window.update_snapshot(snap_native)
        assert window.ap_connect_button.isEnabled() is True
        window.ap_connect_button.click()
        assert events["connect"][-1] == ("Home", "aa:bb:cc:dd:ee:01")

        window.update_snapshot(dict(snap_native, pinned_network="Home"))
        window.network_pin_button.click()
        assert events["pin"][-1] == ""

        window.update_snapshot(dict(snap_native, profiles=[], visible=[
            {"ssid": "", "auth": "Open", "signal": 30, "bsses": [
                {"bssid": "cc:cc:cc:cc:cc:01", "signal": 30, "band": "2.4 GHz",
                 "channel": "6"}]}], pinned_network=""))
        assert window.network_connect_button.isEnabled() is False
        assert window.network_pin_button.isEnabled() is False
        assert window.ap_connect_button.isEnabled() is False

        window.networks_button.click()
        assert events["networks"] == [1]
        assert window.settings_scroll.widget() is window.settings_panel
        window.settings_panel._inputs["probe_interval_s"].setValue(50)
        window.save_settings_button.click()
        assert cfg.probe_interval_s == 50
        assert events["saved"] == [1]
        assert window.settings_status.text() == "Settings applied."
        window.restore_settings_button.click()
        assert window.settings_panel._inputs["probe_interval_s"].value() == \
            Config().probe_interval_s
    finally:
        window.close()


def test_dashboard_paused_state_and_empty_snapshot(qapp):
    cfg = Config(mode="manual", paused=True)
    window = DashboardWindow(cfg)
    try:
        window.update_snapshot({})
        assert window.heading.text() == "Not connected"
        assert window.detail.text() == ""
        assert window.note.text() == ""
        assert window.mode_combo.currentData() == "manual"
        assert window.pin_combo.currentData() == ""
        assert window.explanation.toPlainText() == "No decision recorded yet."

        window.update_snapshot({
            "mode": "automatic", "paused": True, "pinned_network": "",
            "temp_pause_until": None, "pause_remaining_s": 0, "status": {}, "profiles": [],
            "visible": [], "history": [], "switches": [], "decision": {}, "engine": {},
        })
        assert window.pause_check.isChecked() is True
        assert window.pause_status.text() == "Paused persistently"
        assert window.undo_button.isEnabled() is False
        assert window.recommendation_box.isHidden()
        assert window.networks_table.rowCount() == 0
        assert window.aps_table.rowCount() == 0
        assert window.performance_table.rowCount() == 0
        assert window.switches_table.rowCount() == 0

        window.update_snapshot({
            "mode": "automatic", "paused": False, "pinned_network": "Home",
            "temp_pause_until": TS, "pause_remaining_s": 0, "status": {}, "profiles": [],
            "visible": [], "history": [], "switches": [], "decision": {}, "engine": {},
        })
        assert window.pin_combo.currentText() == "Home (not currently saved)"
        assert window.pause_check.isChecked() is False
        assert window.pause_status.text() == "Automatic checking active"
    finally:
        window.close()


def test_dashboard_diagnostics_are_redacted_by_default_and_can_opt_in(qapp, tmp_path):
    window = DashboardWindow(Config(), "wlanapi")
    window.show()
    try:
        window.update_snapshot(_full_snapshot())
        qapp.processEvents()

        report_text = window.diagnostics_text.toPlainText()
        report = json.loads(report_text)
        assert report["redacted"] is True
        assert report["current"]["ssid"].startswith("<redacted-name-")
        assert report["current"]["bssid"].startswith("<redacted-bssid-")
        assert report["pinned_network"].startswith("<redacted-name-")
        for secret in ("HomeNet", "OfficeNet", "CafeNet", "aa:bb:cc:dd:ee:01",
                       "bb:bb:bb:bb:bb:01", "Home", "Office", "Cafe",
                       "password", "key=", "<WLANProfile"):
            assert secret not in report_text, secret

        assert window.diagnostics_report_text(include_identifiers=True) != report_text
        assert "HomeNet" in window.diagnostics_report_text(include_identifiers=True)

        window.diagnostics_include.setChecked(True)
        opt_in_text = window.diagnostics_text.toPlainText()
        opt_in = json.loads(opt_in_text)
        assert opt_in["redacted"] is False
        assert "HomeNet" in opt_in_text and "aa:bb:cc:dd:ee:01" in opt_in_text
        assert "password" not in opt_in_text.lower()
        assert "profilexml" not in opt_in_text.lower()

        window.diagnostics_include.setChecked(False)
        assert json.loads(window.diagnostics_text.toPlainText())["redacted"] is True

        window.copy_diagnostics()
        clipboard = QGuiApplication.clipboard()
        assert clipboard.text() == window.diagnostics_text.toPlainText()
        assert "Copied" in window.diagnostics_status.text()

        target = tmp_path / "diagnostics.json"
        assert window.save_diagnostics_to(target) is True
        saved_text = target.read_text(encoding="utf-8")
        saved = json.loads(saved_text)
        assert saved["redacted"] is True
        assert saved["current"]["ssid"] == report["current"]["ssid"]
        assert "HomeNet" not in saved_text
        assert str(target) in window.diagnostics_status.text()
        assert "redacted" in window.diagnostics_status.text()
        assert window.diagnostics_text.toPlainText() == saved_text

        window.diagnostics_include.setChecked(True)
        opt_in_target = tmp_path / "diagnostics-opt-in.json"
        assert window.save_diagnostics_to(opt_in_target) is True
        assert "identifiers included" in window.diagnostics_status.text()
        assert json.loads(opt_in_target.read_text(encoding="utf-8"))["redacted"] is False
        assert window.diagnostics_text.toPlainText() == opt_in_target.read_text(encoding="utf-8")
        window.diagnostics_include.setChecked(False)

        assert window.save_diagnostics_to(tmp_path) is False
        assert window.diagnostics_status.text().startswith("Could not save diagnostics:")
    finally:
        window.close()


def test_dashboard_refresh_button_updates_diagnostics_after_snapshot_changes(qapp):
    window = DashboardWindow(Config(), "wlanapi")
    try:
        window.update_snapshot({"status": {"ssid": "HiddenName", "state": "good"},
                                "visible": [], "profiles": [], "switches": [], "history": []})
        assert "HiddenName" not in window.diagnostics_text.toPlainText()
        window.update_snapshot({"status": {"ssid": "OtherName", "state": "good"},
                                "visible": [], "profiles": [], "switches": [], "history": []})
        window.diagnostics_refresh_button.click()
        assert "OtherName" not in window.diagnostics_text.toPlainText()
        assert "<redacted-name-" in window.diagnostics_text.toPlainText()
    finally:
        window.close()


def test_history_chart_handles_data_gaps_invalid_values_and_empty_state(qapp):
    chart = HistoryChart("Latency", "ms", "#2563eb")
    chart.resize(320, 140)
    assert chart.is_empty()
    assert chart.empty_text() == "No latency history yet."
    assert "No latency history yet." in chart.accessibleDescription()
    assert not chart.grab().isNull()

    chart.set_points([(30, 30), (10, 10), (20, None), ("bad", 5), (None, 5), (40, "oops")])
    assert chart.points() == [(10.0, 10.0), (30.0, 30.0)]
    assert not chart.is_empty()
    description = chart.accessibleDescription()
    assert "2 samples" in description
    assert "latest 30.0 ms" in description
    assert "range 10.0–30.0 ms" in description
    chart.show()
    qapp.processEvents()
    assert not chart.grab().isNull()

    chart.set_points([(1, 10), (2, 20), (1000, 30)], "No latency data.")
    assert chart.empty_text() == "No latency data."
    assert chart.points() == [(1.0, 10.0), (2.0, 20.0), (1000.0, 30.0)]
    assert not chart.grab().isNull()

    chart.set_points([], "Nothing yet.")
    assert chart.is_empty()
    assert chart.empty_text() == "Nothing yet."
    assert chart.accessibleDescription() == "Nothing yet."
    chart.set_points([(10, 50)], "No latency history yet.")
    assert chart.empty_text() == "No latency history yet."
    assert chart.points() == [(10.0, 50.0)]
    chart.close()


def test_dashboard_charts_show_history_and_empty_states(qapp):
    window = DashboardWindow(Config(), "wlanapi")
    window.show()
    charts = (window.latency_chart, window.jitter_chart, window.loss_chart,
              window.signal_chart, window.throughput_chart)
    try:
        window.update_snapshot(_full_snapshot())
        qapp.processEvents()
        assert window.latency_chart.points() == [(TS - 5, 18.2)]
        assert window.jitter_chart.points() == [(TS - 5, 1.5)]
        assert window.loss_chart.points() == [(TS - 5, 1.0)]
        assert window.signal_chart.points() == [(TS - 5, 80.0)]
        assert window.throughput_chart.points() == [(TS - 5, 92.4)]
        assert window.performance_empty.isHidden()
        for chart in charts:
            assert not chart.is_empty()
            assert chart.accessibleName().endswith("history chart")
            assert "samples" in chart.accessibleDescription()
            assert not chart.grab().isNull()

        window.update_snapshot(dict(_full_snapshot(), history=[]))
        qapp.processEvents()
        for chart in charts:
            assert chart.is_empty()
            assert chart.empty_text().startswith("No ")
            assert "history yet" in chart.empty_text()
            assert not chart.grab().isNull()
        assert not window.performance_empty.isHidden()
        assert "No probe history yet." in window.performance_empty.text()
        assert window.performance_count.text() == "No recent probes"

        legacy = dict(_full_snapshot(), history=[
            {"ts": TS - 5, "network": "HomeNet", "bssid": "aa:bb:cc:dd:ee:01", "ok": True,
             "latency_ms": 12.0, "jitter_ms": 2.0, "loss": 0.0, "speed_mbps": 50.0,
             "captive": False, "error": ""},
        ])
        window.update_snapshot(legacy)
        assert window.latency_chart.points() == [(TS - 5, 12.0)]
        assert window.jitter_chart.points() == [(TS - 5, 2.0)]
        assert window.loss_chart.points() == [(TS - 5, 0.0)]
        assert window.throughput_chart.points() == [(TS - 5, 50.0)]
        assert window.signal_chart.is_empty()
        assert "Older results may not include signal" in window.signal_chart.empty_text()
        perf = [window.performance_table.item(0, c).text() for c in range(11)]
        assert perf[6] == "0%" and perf[7] == "—"
        assert window.performance_empty.isHidden()

        failed = dict(_full_snapshot(), history=[
            {"ts": TS - 5, "network": "HomeNet", "bssid": "aa:bb:cc:dd:ee:01", "signal": 55,
             "ok": False, "latency_ms": None, "jitter_ms": None, "loss": 1.0,
             "speed_mbps": None, "captive": False, "error": "timeout"},
        ])
        window.update_snapshot(failed)
        assert window.latency_chart.is_empty()
        assert window.latency_chart.empty_text() == \
            "No successful latency measurements yet."
        assert window.jitter_chart.is_empty()
        assert window.loss_chart.points() == [(TS - 5, 100.0)]
        assert window.signal_chart.points() == [(TS - 5, 55.0)]
        assert window.throughput_chart.is_empty()
        assert not window.performance_empty.isHidden()
        assert "No successful probes recorded yet" in window.performance_empty.text()
        assert window.performance_count.text() == "1 recent probe · 0 successful"
        failed_row = [window.performance_table.item(0, c).text() for c in range(11)]
        assert failed_row[3] == "Failed"
        assert failed_row[6] == "100%" and failed_row[7] == "55%"
        assert failed_row[10] == "timeout"
    finally:
        window.close()


def test_dashboard_preserves_network_and_access_point_selection_by_identity(qapp):
    window = DashboardWindow(Config(), "wlanapi")
    try:
        window.update_snapshot(_full_snapshot())
        network_row = next(i for i, row in enumerate(window._network_rows)
                           if row["ssid"] == "OfficeNet")
        window.networks_table.setCurrentCell(network_row, 0)
        ap_row = next(i for i, row in enumerate(window._ap_rows)
                      if row["bssid"] == "bb:bb:bb:bb:bb:01")
        window.aps_table.setCurrentCell(ap_row, 0)
        assert window.network_connect_button.isEnabled()
        assert window.ap_connect_button.isEnabled()

        snap = _full_snapshot()
        home = dict(snap["visible"][0])
        home["signal"] = 50
        home["bsses"] = list(reversed(home["bsses"]))
        reordered = [snap["visible"][1], home, snap["visible"][2]]
        window.update_snapshot(dict(snap, visible=reordered))

        assert window._selected_network()["ssid"] == "OfficeNet"
        assert window.networks_table.currentRow() == 0
        assert window.networks_table.item(0, 0).text() == "OfficeNet"
        assert window.network_connect_button.isEnabled()

        assert window._selected_ap()["bssid"] == "bb:bb:bb:bb:bb:01"
        assert window.aps_table.currentRow() == 0
        assert window.aps_table.item(0, 1).text() == "bb:bb:bb:bb:bb:01"
        assert window.ap_connect_button.isEnabled()

        window.update_snapshot(dict(snap, visible=[snap["visible"][0]]))
        assert window._selected_network()["ssid"] == "HomeNet"
        assert window._selected_ap()["bssid"] == "aa:bb:cc:dd:ee:01"
    finally:
        window.close()


def test_dashboard_search_filters_networks_and_access_points(qapp):
    window = DashboardWindow(Config(), "wlanapi")
    try:
        window.update_snapshot(_full_snapshot())
        assert window.network_search.accessibleName() == "Search available networks"
        assert "filters" in window.network_search.accessibleDescription().lower()

        window.network_search.setText("office")
        assert window.networks_table.rowCount() == 1
        assert window.networks_table.item(0, 0).text() == "OfficeNet"
        assert window.networks_count.text() == "1 of 3 visible networks"
        assert window._selected_network()["ssid"] == "OfficeNet"
        assert window.network_connect_button.isEnabled()
        assert "1 of 3 visible networks shown" in \
            window.networks_table.accessibleDescription()

        window.networks_table.setCurrentCell(0, 0)
        window.network_search.setText("")
        assert window.networks_table.rowCount() == 3
        assert window._selected_network()["ssid"] == "OfficeNet"

        window.network_search.setText("zzz")
        assert window.networks_table.rowCount() == 0
        assert not window.networks_empty.isHidden()
        assert 'No networks match "zzz".' in window.networks_empty.text()
        assert window.network_connect_button.isEnabled() is False
        assert window.network_pin_button.isEnabled() is False

        window.network_search.setText("hidden")
        assert window.networks_table.rowCount() == 1
        assert window.networks_table.item(0, 0).text() == "<hidden>"
        window.network_search.setText("")

        assert window.ap_search.accessibleName() == "Search individual access points"
        assert "filters" in window.ap_search.accessibleDescription().lower()
        window.ap_search.setText("acme")
        assert window.aps_table.rowCount() == 1
        assert window.aps_table.item(0, 1).text() == "aa:bb:cc:dd:ee:01"
        assert window.aps_table.item(0, 0).text() == "HomeNet"

        window.ap_search.setText("aa:bb:cc:dd:ee:02")
        assert window.aps_table.rowCount() == 1
        assert window._selected_ap()["bssid"] == "aa:bb:cc:dd:ee:02"

        window.ap_search.setText("zzz")
        assert window.aps_table.rowCount() == 0
        assert not window.aps_empty.isHidden()
        assert 'No access points match "zzz".' in window.aps_empty.text()
        assert window.ap_connect_button.isEnabled() is False

        window.ap_search.setText("")
        assert window.aps_table.rowCount() == 4
    finally:
        window.close()


def test_dashboard_sorts_networks_and_access_points_from_headers(qapp):
    window = DashboardWindow(Config(), "wlanapi")
    try:
        window.update_snapshot(_full_snapshot())
        header = window.networks_table.horizontalHeader()
        assert header.isSortIndicatorShown()
        assert header.sortIndicatorSection() == 3
        assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        assert [window.networks_table.item(row, 0).text() for row in range(3)] == \
            ["HomeNet", "OfficeNet", "<hidden>"]

        window.networks_table.setCurrentCell(1, 0)
        header.sectionClicked.emit(3)
        assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        assert [window.networks_table.item(row, 0).text() for row in range(3)] == \
            ["<hidden>", "OfficeNet", "HomeNet"]
        assert window._selected_network()["ssid"] == "OfficeNet"

        header.sectionClicked.emit(3)
        assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        assert [window.networks_table.item(row, 0).text() for row in range(3)] == \
            ["HomeNet", "OfficeNet", "<hidden>"]

        header.sectionClicked.emit(0)
        assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        assert [window.networks_table.item(row, 0).text() for row in range(3)] == \
            ["<hidden>", "HomeNet", "OfficeNet"]
        assert window._selected_network()["ssid"] == "OfficeNet"

        ap_header = window.aps_table.horizontalHeader()
        assert ap_header.isSortIndicatorShown() is False
        assert [window.aps_table.item(row, 1).text() for row in range(4)] == \
            ["aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02",
             "bb:bb:bb:bb:bb:01", "cc:cc:cc:cc:cc:01"]
        window.aps_table.setCurrentCell(2, 0)
        ap_header.sectionClicked.emit(2)
        assert ap_header.isSortIndicatorShown()
        assert ap_header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        assert [window.aps_table.item(row, 1).text() for row in range(4)] == \
            ["aa:bb:cc:dd:ee:01", "bb:bb:bb:bb:bb:01",
             "aa:bb:cc:dd:ee:02", "cc:cc:cc:cc:cc:01"]
        assert window._selected_ap()["bssid"] == "bb:bb:bb:bb:bb:01"

        ap_header.sectionClicked.emit(2)
        assert ap_header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        assert [window.aps_table.item(row, 1).text() for row in range(4)] == \
            ["cc:cc:cc:cc:cc:01", "aa:bb:cc:dd:ee:02",
             "bb:bb:bb:bb:bb:01", "aa:bb:cc:dd:ee:01"]
        assert window._selected_ap()["bssid"] == "bb:bb:bb:bb:bb:01"

        ap_header.sectionClicked.emit(0)
        assert [window.aps_table.item(row, 0).text() for row in range(4)] == \
            ["<hidden>", "HomeNet", "HomeNet", "OfficeNet"]
    finally:
        window.close()


def test_dashboard_empty_states_and_counts(qapp):
    window = DashboardWindow(Config(), "wlanapi")
    try:
        window.update_snapshot({})
        assert window.networks_table.rowCount() == 0
        assert not window.networks_empty.isHidden()
        assert "No visible networks" in window.networks_empty.text()
        assert "scanning is unavailable" in window.networks_empty.text()
        assert window.networks_count.text() == "0 visible networks"
        assert not window.aps_empty.isHidden()
        assert "No visible access points" in window.aps_empty.text()
        assert window.aps_count.text() == "0 visible access points"
        assert not window.performance_empty.isHidden()
        assert "No probe history yet" in window.performance_empty.text()
        assert window.performance_count.text() == "No recent probes"
        assert not window.switches_empty.isHidden()
        assert "No switching history yet" in window.switches_empty.text()
        assert window.switches_count.text() == "No recent switches"
        for table in (window.networks_table, window.aps_table,
                      window.performance_table, window.switches_table):
            assert table.accessibleDescription()
        for label in (window.networks_empty, window.aps_empty,
                      window.performance_empty, window.switches_empty):
            assert label.accessibleName()

        window.update_snapshot(_full_snapshot())
        assert window.networks_empty.isHidden()
        assert window.aps_empty.isHidden()
        assert window.performance_empty.isHidden()
        assert window.switches_empty.isHidden()
        assert window.networks_count.text() == "3 visible networks"
        assert window.aps_count.text() == "4 visible access points"
        assert window.performance_count.text() == "2 recent probes · 1 successful"
        assert window.switches_count.text() == "2 recent switches"
        assert window.latency_chart.accessibleName() == "Latency history chart"
        assert "samples" in window.latency_chart.accessibleDescription()
    finally:
        window.close()
