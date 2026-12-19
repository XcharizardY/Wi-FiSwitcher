import ctypes
import sys

import pytest
from PyQt6 import sip

from wifipicker.tray import (_MSG, PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND, WM_POWERBROADCAST,
                             ResumeWatcher, StatusWindow, ap_summary, is_resume_message)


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
