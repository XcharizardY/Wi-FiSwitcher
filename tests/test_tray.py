import ctypes
import sys
from types import SimpleNamespace
from typing import ClassVar

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import QDialog

from wifipicker import tray as tray_module
from wifipicker.config import Config, load_config
from wifipicker.dashboard import DashboardWindow
from wifipicker.tray import (
    _MSG,
    PBT_APMRESUMEAUTOMATIC,
    PBT_APMRESUMESUSPEND,
    WM_POWERBROADCAST,
    Bridge,
    NetworksDialog,
    ResumeWatcher,
    StatusWindow,
    TrayApp,
    ap_summary,
    is_resume_message,
)

PBT_APMSUSPEND = 0x0004


def test_is_resume_message():
    assert is_resume_message(WM_POWERBROADCAST, PBT_APMRESUMESUSPEND)
    assert is_resume_message(WM_POWERBROADCAST, PBT_APMRESUMEAUTOMATIC)
    assert not is_resume_message(WM_POWERBROADCAST, PBT_APMSUSPEND)
    assert not is_resume_message(0x0010, PBT_APMRESUMEAUTOMATIC)  # WM_CLOSE


@pytest.mark.skipif(sys.platform != "win32", reason="WM_POWERBROADCAST is Windows-only")
def test_resume_watcher_fires_only_on_resume():
    fired = []
    watcher = ResumeWatcher(lambda: fired.append(1))

    def deliver(message: int, wparam: int):
        msg = _MSG(None, message, wparam, 0)
        result = watcher.nativeEventFilter(b"windows_generic_MSG", sip.voidptr(ctypes.addressof(msg)))
        assert result[0] is False

    deliver(WM_POWERBROADCAST, PBT_APMSUSPEND)
    deliver(0x0010, PBT_APMRESUMEAUTOMATIC)
    assert fired == []
    deliver(WM_POWERBROADCAST, PBT_APMRESUMEAUTOMATIC)
    assert fired == [1]
    deliver(WM_POWERBROADCAST, PBT_APMRESUMESUSPEND)
    assert fired == [1, 1]


def test_ap_summary_formats_partial_access_point_fields():
    assert ap_summary({}) == []
    assert ap_summary({"bssid": "aa", "channel": "6", "tx_rate_mbps": 300.0}) == [
        "AP aa", "ch 6", "Link tx 300 Mbps"]
    assert ap_summary({"band": "2.4 GHz", "rx_rate_mbps": 144.4}) == [
        "2.4 GHz", "Link rx 144.4 Mbps"]
    assert ap_summary({"band": "6 GHz", "channel": "37", "rssi_dbm": 0}) == [
        "6 GHz ch 37", "0 dBm"]


def test_status_window_shows_access_point_and_link_rates(qapp):
    win = StatusWindow(lambda: None, lambda: None, lambda: None)
    win.update_status({
        "state": "good", "ssid": "HomeNet", "profile": "HomeNet", "signal": 82, "quality": 75,
        "score": 70, "latency_ms": 21.4, "loss": 0.01, "captive": False,
        "note": "Steered to a stronger access point (signal 50% → 80%)",
        "bssid": "aa:bb:cc:dd:ee:ff", "band": "5 GHz", "channel": "149",
        "rssi_dbm": -55, "rx_rate_mbps": 866.7, "tx_rate_mbps": 780.0,
    })
    detail = win.detail.text()
    assert "AP aa:bb:cc:dd:ee:ff" in detail
    assert "5 GHz ch 149" in detail and "-55 dBm" in detail
    assert "Link 866.7/780 Mbps" in detail
    assert win.detail.toolTip() == ("AP aa:bb:cc:dd:ee:ff · 5 GHz ch 149 · -55 dBm · "
                                    "Link 866.7/780 Mbps")
    assert win.note.text() == "Steered to a stronger access point (signal 50% → 80%)"
    win.update_status({"state": "disconnected", "note": "Wi-Fi is not connected"})
    assert win.detail.toolTip() == ""


def test_status_window_updates_labels_and_buttons(qapp):
    calls = []
    win = StatusWindow(lambda: calls.append("check"), lambda: calls.append("networks"),
                       lambda: calls.append("settings"))
    win.update_status({
        "state": "good", "ssid": "HomeNet", "profile": "HomeNet", "signal": 82, "quality": 75,
        "score": 70, "latency_ms": 21.4, "loss": 0.01, "captive": False,
        "note": "Current network is fine",
    })
    assert win.heading.text() == "HomeNet"
    assert "Connected · Good" in win.detail.text()
    assert "Signal 82%" in win.detail.text()
    assert "Quality 75" in win.detail.text()
    assert "Latency 21 ms" in win.detail.text()
    assert "Loss 1%" in win.detail.text()
    assert win.note.text() == "Current network is fine"
    assert win.last.text() == "No switch yet this session"

    win.update_event({"from": "Home", "to": "Office", "old_score": 70, "new_quality": 88, "ts": 0})
    assert "Home → Office" in win.last.text()
    assert "quality 88" in win.last.text()

    win.update_status({"state": "disconnected", "note": "Wi-Fi is not connected"})
    assert win.heading.text() == "Not connected"
    assert win.detail.text() == ""
    assert win.note.text() == "Wi-Fi is not connected"

    win.update_status({"state": "paused", "note": "Paused"})
    assert win.heading.text() == "Paused"

    win.update_status({"state": "error", "note": "Wi-Fi backend error, retrying"})
    assert win.heading.text() == "Wi-Fi error"

    win.check_button.click()
    assert calls == ["check"]

    win.show()
    qapp.processEvents()
    win.close()
    qapp.processEvents()
    assert not win.isVisible()

@pytest.fixture
def fake_tray_icon(monkeypatch):
    class FakeMessageIcon:
        Question = "question"
        Information = "information"
        Warning = "warning"

    class FakeTrayIcon(QObject):
        messageClicked = pyqtSignal()
        MessageIcon = FakeMessageIcon
        instances: ClassVar[list["FakeTrayIcon"]] = []

        def __init__(self, icon=None):
            super().__init__()
            self.icon = icon
            self.tooltip = ""
            self.context_menu = None
            self.messages = []
            self.shown = False
            FakeTrayIcon.instances.append(self)

        def setIcon(self, icon):
            self.icon = icon

        def setToolTip(self, text):
            self.tooltip = text

        def setContextMenu(self, menu):
            self.context_menu = menu

        def show(self):
            self.shown = True

        def hide(self):
            self.shown = False

        def showMessage(self, title, body, icon=None, msecs=0):
            self.messages.append((title, body, icon, msecs))

    monkeypatch.setattr(tray_module, "QSystemTrayIcon", FakeTrayIcon)
    return FakeTrayIcon


class FakeScheduler:
    def __init__(self, backend="wlanapi"):
        self.wlan = SimpleNamespace(backend=backend)
        self.calls = []
        self.on_config_change = None

    def check_now(self):
        self.calls.append(("check_now",))

    def request_set_mode(self, mode):
        self.calls.append(("mode", mode))

    def request_set_pin(self, profile):
        self.calls.append(("pin", profile))

    def request_set_paused(self, paused):
        self.calls.append(("paused", paused))

    def request_temporary_pause(self, seconds):
        self.calls.append(("temp_pause", seconds))

    def request_confirm(self, profile):
        self.calls.append(("confirm", profile))

    def request_dismiss_recommendation(self):
        self.calls.append(("dismiss",))

    def request_connect(self, profile, bssid=None):
        self.calls.append(("connect", profile, bssid))

    def request_undo(self):
        self.calls.append(("undo",))

    def request_snapshot(self):
        self.calls.append(("snapshot",))

    def profiles(self, refresh=False):
        return []


def _snapshot_for_tray():
    return {
        "mode": "confirm", "pinned_network": "", "paused": False, "backend": "wlanapi",
        "status": {"state": "good", "ssid": "HomeNet", "profile": "Home", "signal": 80,
                   "quality": 75, "score": 70, "latency_ms": 18.0, "note": "Current network is fine"},
        "profiles": [{"name": "Home", "ssid": "HomeNet"},
                     {"name": "Office", "ssid": "OfficeNet"}],
        "visible": [
            {"ssid": "HomeNet", "auth": "WPA2-Personal", "signal": 80, "bsses": [
                {"bssid": "aa:bb:cc:dd:ee:01", "signal": 80, "band": "5 GHz", "channel": "36"},
                {"bssid": "aa:bb:cc:dd:ee:02", "signal": 55, "band": "5 GHz", "channel": "149"},
            ]},
            {"ssid": "Neighbor", "auth": "WPA2-Personal", "signal": 40, "bsses": [
                {"bssid": "ff:ee:dd:cc:bb:aa", "signal": 40, "band": "2.4 GHz", "channel": "6"},
            ]},
        ],
        "history": [], "switches": [],
        "recommendation": {"id": "rec-1", "profile": "Office", "ssid": "OfficeNet",
                           "from": "HomeNet", "reason": "Better measured score",
                           "score": 90, "current_score": 40, "emergency": False},
        "decision": {"mode": "confirm", "target": "Office"},
        "engine": {"undo_available": False},
    }


def test_tray_dashboard_routes_controls_to_scheduler_and_saves_settings(
        qapp, tmp_path, fake_tray_icon, monkeypatch):
    cfg = Config()
    cfg_path = tmp_path / "config.json"
    sched = FakeScheduler()
    bridge = Bridge()
    app = TrayApp(cfg, cfg_path, sched, bridge, tmp_path)
    try:
        assert callable(sched.on_config_change)
        tray = fake_tray_icon.instances[-1]
        assert tray.shown is True
        assert app.undo_action.isEnabled() is False

        app.show_status()
        dash = app.status_window
        assert isinstance(dash, DashboardWindow)
        assert sched.calls == [("snapshot",)]
        assert dash.isVisible()
        qapp.processEvents()
        app.show_status()
        assert app.status_window is dash
        assert sched.calls == [("snapshot",)]

        sched.calls.clear()
        dash.check_button.click()
        dash.pause_15_button.click()
        dash.pause_60_button.click()
        dash.temp_minutes.setValue(12)
        dash.pause_custom_button.click()
        dash.resume_button.click()
        assert sched.calls == [
            ("check_now",), ("temp_pause", 900.0), ("temp_pause", 3600.0),
            ("temp_pause", 720.0), ("temp_pause", 0.0),
        ]

        sched.calls.clear()
        dash.mode_combo.setCurrentIndex(dash.mode_combo.findData("confirm"))
        assert sched.calls == [("mode", "confirm")]

        dash.update_snapshot(_snapshot_for_tray())
        sched.calls.clear()
        dash.pin_combo.setCurrentIndex(dash.pin_combo.findData("Office"))
        assert sched.calls == [("pin", "Office")]

        dash.confirm_button.click()
        dash.dismiss_button.click()
        dash.pause_check.setChecked(True)
        assert sched.calls[-3:] == [("confirm", "Office"), ("dismiss",), ("paused", True)]

        sched.calls.clear()
        home_net_row = next(i for i, row in enumerate(dash._network_rows) if row["profile"] == "Home")
        dash.networks_table.setCurrentCell(home_net_row, 0)
        dash.network_connect_button.click()
        home_ap_row = next(i for i, row in enumerate(dash._ap_rows)
                           if row["bssid"] == "aa:bb:cc:dd:ee:02")
        dash.aps_table.setCurrentCell(home_ap_row, 0)
        dash.ap_connect_button.click()
        assert sched.calls == [("connect", "Home", None), ("connect", "Home", "aa:bb:cc:dd:ee:02")]

        sched.calls.clear()
        dash.settings_panel._inputs["probe_interval_s"].setValue(45)
        dash.save_settings_button.click()
        assert cfg.probe_interval_s == 45
        assert load_config(cfg_path).probe_interval_s == 45
        assert ("check_now",) in sched.calls
        assert dash.settings_status.text() == "Settings applied."
    finally:
        if app.status_window is not None:
            app.status_window.close()
        app.tray.hide()


def test_tray_recommendation_notifications_dedupe_and_click_confirms(
        qapp, tmp_path, fake_tray_icon):
    cfg = Config()
    sched = FakeScheduler()
    bridge = Bridge()
    app = TrayApp(cfg, tmp_path / "config.json", sched, bridge, tmp_path)
    try:
        app.show_status()
        tray = fake_tray_icon.instances[-1]
        dash = app.status_window
        base = _snapshot_for_tray()
        bridge.snapshot.emit(base)
        assert len(tray.messages) == 1
        title, body, _icon, msecs = tray.messages[0]
        assert title == "Confirm network switch" and msecs == 15000
        assert "Better measured score" in body and "OfficeNet" in body
        assert "Click here to confirm" in body
        assert dash.recommendation_label.text().startswith("Recommended switch: OfficeNet")
        assert not dash.recommendation_box.isHidden()

        bridge.snapshot.emit(dict(base))
        assert len(tray.messages) == 1

        tray.messageClicked.emit()
        assert sched.calls[-1] == ("confirm", "Office")

        emergency = dict(base)
        emergency["recommendation"] = dict(base["recommendation"], id="rec-2", emergency=True)
        bridge.snapshot.emit(emergency)
        assert len(tray.messages) == 2
        assert tray.messages[-1][0] == "Confirm emergency switch"
        assert dash.recommendation_box.title() == "Emergency switch recommendation"

        bridge.snapshot.emit(dict(base, recommendation=None))
        assert dash.recommendation_box.isHidden()
        bridge.snapshot.emit(base)
        assert len(tray.messages) == 3

        sched.calls.clear()
        app._confirm_recommendation("")
        assert sched.calls == [("confirm", "Office")]
        tray.messageClicked.emit()
        assert sched.calls[-1] == ("confirm", "Office")
    finally:
        if app.status_window is not None:
            app.status_window.close()
        app.tray.hide()


def test_tray_status_snapshot_pause_sync_and_switch_undo_warning(
        qapp, tmp_path, fake_tray_icon):
    cfg = Config(notify_switches=True, undo_window_s=30)
    sched = FakeScheduler()
    bridge = Bridge()
    app = TrayApp(cfg, tmp_path / "config.json", sched, bridge, tmp_path)
    try:
        tray = fake_tray_icon.instances[-1]
        bridge.status.emit({"state": "good", "ssid": "HomeNet", "profile": "Home", "signal": 81,
                            "quality": 76, "score": 72, "latency_ms": 21.2,
                            "note": "Current network is fine"})
        assert "HomeNet" in tray.tooltip and "quality 76" in tray.tooltip
        assert "HomeNet" in app.status_action.text() and "21 ms" in app.status_action.text()
        assert app.note_action.text() == "Current network is fine"

        bridge.status.emit({"state": "disconnected", "note": "Wi-Fi is not connected"})
        assert app.status_action.text() == "Wi-Fi is not connected"
        assert app.note_action.text() == ""

        sched.calls.clear()
        bridge.snapshot.emit({**_snapshot_for_tray(), "paused": True})
        assert app.pause_action.isChecked() is True
        assert sched.calls == []
        app.pause_action.setChecked(False)
        assert sched.calls == [("paused", False)]

        app.show_status()
        dash = app.status_window
        bridge.switched.emit({"from": "HomeNet", "to": "OfficeNet", "old_score": 42,
                              "new_quality": 88, "ts": 1700000000})
        assert app.undo_action.isEnabled()
        assert app.undo_action.text() == "Undo: go back to HomeNet"
        assert app._undo_timer.isActive() and app._undo_timer.interval() == 30000
        assert tray.messages[-1][0] == "Switched to OfficeNet"
        assert "Quality 88" in tray.messages[-1][1]
        assert "was 42 on HomeNet" in tray.messages[-1][1]
        assert "HomeNet" in dash.last.text() and "OfficeNet" in dash.last.text()

        sched.calls.clear()
        tray.messageClicked.emit()
        assert sched.calls == [("undo",)]

        bridge.warning.emit("Possible evil twin detected")
        assert tray.messages[-1][0] == "WifiPicker security warning"
        sched.calls.clear()
        tray.messageClicked.emit()
        assert sched.calls == []

        app.undo_action.trigger()
        assert sched.calls == []

        bridge.switched.emit({"from": "HomeNet", "to": "OfficeNet", "old_score": 42,
                              "new_quality": None, "ts": 0})
        app.undo_action.trigger()
        assert sched.calls == [("undo",)]
        assert "Left HomeNet" in tray.messages[-1][1]
    finally:
        if app.status_window is not None:
            app.status_window.close()
        app.tray.hide()


def test_tray_switch_notifications_can_be_disabled(qapp, tmp_path, fake_tray_icon):
    cfg = Config(notify_switches=False)
    sched = FakeScheduler()
    app = TrayApp(cfg, tmp_path / "config.json", sched, Bridge(), tmp_path)
    try:
        tray = fake_tray_icon.instances[-1]
        app.on_switched({"from": "HomeNet", "to": "OfficeNet", "old_score": 42,
                         "new_quality": None, "ts": 0})
        assert app.undo_action.isEnabled() is True
        assert tray.messages == []
    finally:
        app.tray.hide()


def test_tray_persist_config_reports_errors_and_releases_lock(
        qapp, tmp_path, fake_tray_icon, monkeypatch):
    cfg = Config(mode="manual", pinned_network="Home")
    cfg_path = tmp_path / "nested" / "config.json"
    sched = FakeScheduler()
    app = TrayApp(cfg, cfg_path, sched, Bridge(), tmp_path)
    try:
        assert app._last_snapshot == {}
        real_save = tray_module.save_config

        def fail_save(*_args):
            raise OSError("disk full")

        monkeypatch.setattr(tray_module, "save_config", fail_save)
        assert app.persist_config() is False
        assert app._config_lock.acquire(blocking=False)
        app._config_lock.release()

        monkeypatch.setattr(tray_module, "save_config", real_save)
        assert app.persist_config() is True
        loaded = load_config(cfg_path)
        assert loaded.mode == "manual" and loaded.pinned_network == "Home"
    finally:
        app.tray.hide()


class _LegacyScheduler:
    def __init__(self, backend="netsh"):
        self.wlan = SimpleNamespace(backend=backend)
        self.calls = []

    def check_now(self):
        self.calls.append("check_now")


def test_tray_set_paused_falls_back_to_config_when_scheduler_has_no_request_api(
        qapp, tmp_path, fake_tray_icon):
    cfg = Config()
    sched = _LegacyScheduler()
    cfg_path = tmp_path / "config.json"
    app = TrayApp(cfg, cfg_path, sched, Bridge(), tmp_path)
    try:
        app.pause_action.setChecked(True)
        assert cfg.paused is True
        assert load_config(cfg_path).paused is True
        assert sched.calls == ["check_now"]
        app.pause_action.setChecked(False)
        assert cfg.paused is False
        assert load_config(cfg_path).paused is False
        assert sched.calls == ["check_now", "check_now"]
    finally:
        app.tray.hide()


def test_tray_request_helpers_ignore_missing_api_and_empty_profile(qapp, tmp_path, fake_tray_icon):
    sched = FakeScheduler(backend="netsh")
    app = TrayApp(Config(), tmp_path / "config.json", sched, Bridge(), tmp_path)
    try:
        app._confirm_recommendation("")
        app._request_connect("", "aa")
        app._request_connect("Home", "")
        app._request_connect("Home", "aa:bb")
        app._set_mode("manual")
        app._set_pin("Home")
        app._set_paused_request(True)
        app.request_temporary_pause(60)
        app._dismiss_recommendation()
        assert sched.calls == [
            ("connect", "Home", None), ("connect", "Home", "aa:bb"),
            ("mode", "manual"), ("pin", "Home"), ("paused", True),
            ("temp_pause", 60.0), ("dismiss",),
        ]

        legacy_cfg = Config()
        legacy = TrayApp(legacy_cfg, tmp_path / "legacy.json", _LegacyScheduler(), Bridge(), tmp_path)
        try:
            legacy._confirm_recommendation("Office")
            legacy._request_connect("Home", "aa")
            legacy._set_mode("manual")
            legacy._set_pin("Home")
            legacy.request_temporary_pause(60)
            legacy._dismiss_recommendation()
            assert legacy._last_snapshot == {}
        finally:
            legacy.tray.hide()
    finally:
        app.tray.hide()


def test_ap_summary_includes_labelled_measured_and_advertised_fields():
    parts = ap_summary({
        "bssid": "aa:bb:cc:dd:ee:ff", "band": "6 GHz", "channel": "37", "rssi_dbm": -48,
        "width_mhz": 320, "phy": "Wi-Fi 7", "max_rate_mbps": 5764.8, "vendor": "Acme",
        "model": "X1", "features": ("802.11k", "802.11r"), "channel_utilization": 35,
        "station_count": 4, "bssid_congestion": 3,
    })
    assert parts == [
        "AP aa:bb:cc:dd:ee:ff", "6 GHz ch 37", "-48 dBm", "width 320 MHz", "Wi-Fi 7",
        "max theoretical 5764.8 Mbps", "Acme X1", "features 802.11k/802.11r",
        "advertised channel utilization 35%", "stations 4", "congestion 3 visible BSSIDs",
    ]


def test_networks_dialog_applies_allow_and_deny_lists_with_deny_winning(qapp):
    profiles = [
        SimpleNamespace(name="Home", auth=["WPA2-Personal"], secure=True),
        SimpleNamespace(name="OpenCafe", auth=["Open"], secure=False),
    ]
    cfg = Config(allow_list=["Home"], deny_list=["OpenCafe"])
    dialog = NetworksDialog(profiles, cfg)
    assert dialog.table.item(0, 2).checkState() == Qt.CheckState.Checked
    assert dialog.table.item(1, 3).checkState() == Qt.CheckState.Checked
    dialog.table.item(0, 3).setCheckState(Qt.CheckState.Checked)
    dialog.apply(cfg)
    assert cfg.allow_list == []
    assert cfg.deny_list == ["Home", "OpenCafe"]


def test_tray_open_networks_requests_profiles_through_scheduler_queue(
        qapp, tmp_path, fake_tray_icon, monkeypatch):
    class ProfileScheduler(FakeScheduler):
        def request_profiles(self, refresh=True):
            self.calls.append(("request_profiles", refresh))
            return []

        def profiles(self, refresh=False):
            self.calls.append(("profiles", refresh))
            return []

    shown = []

    class FakeDialog:
        def __init__(self, profiles, cfg):
            shown.append(list(profiles))
            self.profiles = list(profiles)

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(tray_module, "NetworksDialog", FakeDialog)
    sched = ProfileScheduler()
    app = TrayApp(Config(), tmp_path / "config.json", sched, Bridge(), tmp_path)
    try:
        app.open_networks()
        assert sched.calls == [("request_profiles", True)]
        assert shown == [[]]
    finally:
        app.tray.hide()

    legacy_sched = FakeScheduler()
    legacy = TrayApp(Config(), tmp_path / "legacy.json", legacy_sched, Bridge(), tmp_path)
    try:
        legacy.open_networks()
        assert legacy_sched.calls == []
        assert shown[-1] == []
    finally:
        legacy.tray.hide()
