"""Windows WLAN notifications used to wake the scheduler on connect/disconnect/roam.

Uses its own wlanapi handle so backend recovery never affects notifications.
Any failure just disables notifications; the scheduler timer still works.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
from ctypes import POINTER, Structure, byref, c_uint16, c_uint32, c_ubyte, c_void_p

log = logging.getLogger("wifipicker.wlan_events")

# WLAN_NOTIFICATION_SOURCE_* (l2cmn.h)
WLAN_NOTIFICATION_SOURCE_NONE = 0x0000
WLAN_NOTIFICATION_SOURCE_ACM = 0x0008
WLAN_NOTIFICATION_SOURCE_MSM = 0x0010

# WLAN_NOTIFICATION_ACM codes (wlanapi.h)
_acm_connection_complete = 10
_acm_connection_attempt_fail = 11
_acm_interface_arrival = 13
_acm_interface_removal = 14
_acm_disconnected = 21
_acm_operational_state_change = 27
# WLAN_NOTIFICATION_MSM codes (wlanapi.h)
_msm_connected = 4
_msm_roaming_end = 6
_msm_disconnected = 10
_msm_link_degraded = 15
_msm_link_improved = 16

_ACM_EVENTS = frozenset({
    _acm_connection_complete, _acm_connection_attempt_fail, _acm_interface_arrival,
    _acm_interface_removal, _acm_disconnected, _acm_operational_state_change,
})
_MSM_EVENTS = frozenset({
    _msm_connected, _msm_roaming_end, _msm_disconnected, _msm_link_degraded, _msm_link_improved,
})


def interesting_notification(source: int, code: int) -> bool:
    """True for connection/roam events; ignores scans, signal chatter and other sources."""
    if source == WLAN_NOTIFICATION_SOURCE_ACM:
        return code in _ACM_EVENTS
    if source == WLAN_NOTIFICATION_SOURCE_MSM:
        return code in _MSM_EVENTS
    return False


class GUID(Structure):
    _fields_ = [("Data1", c_uint32), ("Data2", c_uint16), ("Data3", c_uint16),
                ("Data4", c_ubyte * 8)]


class WLAN_NOTIFICATION_DATA(Structure):
    _fields_ = [("NotificationSource", c_uint32), ("NotificationCode", c_uint32),
                ("InterfaceGuid", GUID), ("dwDataSize", c_uint32), ("pData", c_void_p)]


if sys.platform == "win32":
    from ctypes import WINFUNCTYPE as _WINFUNCTYPE

    NOTIFICATION_CALLBACK = _WINFUNCTYPE(None, POINTER(WLAN_NOTIFICATION_DATA), c_void_p)
else:  # pragma: no cover - Windows-only module
    NOTIFICATION_CALLBACK = None


class WlanNotifier:
    """Calls ``callback()`` from a Windows thread on WLAN connect/disconnect/roam events."""

    def __init__(self, callback):
        self._callback = callback
        self._lock = threading.Lock()
        self._api = None
        self._handle = None
        self._cb = None
        if sys.platform != "win32":
            return
        try:
            api = ctypes.WinDLL("wlanapi.dll")
            api.WlanOpenHandle.argtypes = [c_uint32, c_void_p, POINTER(c_uint32), POINTER(c_void_p)]
            api.WlanOpenHandle.restype = c_uint32
            api.WlanCloseHandle.argtypes = [c_void_p, c_void_p]
            api.WlanCloseHandle.restype = c_uint32
            api.WlanRegisterNotification.argtypes = [
                c_void_p, c_uint32, c_uint32, NOTIFICATION_CALLBACK, c_void_p, c_void_p,
                POINTER(c_uint32),
            ]
            api.WlanRegisterNotification.restype = c_uint32
            negotiated, handle = c_uint32(), c_void_p()
            code = api.WlanOpenHandle(2, None, byref(negotiated), byref(handle))
            if code != 0:
                raise OSError(f"WlanOpenHandle failed with Windows error {code}")
            cb = NOTIFICATION_CALLBACK(self._on_notification)
            previous = c_uint32()
            code = api.WlanRegisterNotification(
                handle, WLAN_NOTIFICATION_SOURCE_ACM | WLAN_NOTIFICATION_SOURCE_MSM, 1, cb, None, None,
                byref(previous))
            if code != 0:
                api.WlanCloseHandle(handle, None)
                raise OSError(f"WlanRegisterNotification failed with Windows error {code}")
            self._api, self._handle, self._cb = api, handle, cb
        except Exception as exc:  # notifications are optional; never break startup
            log.warning("WLAN event notifications unavailable: %s", exc)
            self.close()

    def _on_notification(self, data, _context) -> None:
        try:
            if data and interesting_notification(
                    int(data.contents.NotificationSource), int(data.contents.NotificationCode)):
                self._callback()
        except Exception:
            log.exception("WLAN notification handler failed")

    def close(self) -> None:
        with self._lock:
            api, handle, cb = self._api, self._handle, self._cb
            self._handle = None
        if api is not None and handle:
            try:
                api.WlanRegisterNotification(handle, WLAN_NOTIFICATION_SOURCE_NONE, 1, cb, None, None, None)
            except Exception:
                log.debug("could not unregister WLAN notifications", exc_info=True)
            try:
                api.WlanCloseHandle(handle, None)
            except Exception:
                log.debug("could not close WLAN notification handle", exc_info=True)
        with self._lock:
            self._api = None
            self._cb = None
