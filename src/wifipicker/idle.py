"""Detects when the user is idle or busy (input, traffic, calls, fullscreen, VPN)."""
from __future__ import annotations

import ctypes
import sys
import time
from collections.abc import Callable
from typing import Any

from .config import Config

_VPN_HINTS = ("vpn", "tap", "tun", "wireguard", "wg", "openvpn", "nordlynx", "tailscale", "zerotier",
              "anyconnect", "fortinet", "globalprotect", "ppp")
# SHQueryUserNotificationState values that mean a fullscreen/presenting app is active.
# 7 (QUNS_APP) only means a Store app is running, so it is not treated as busy.
_BUSY_NOTIFICATION_STATES = {2: "fullscreen app", 3: "fullscreen game", 4: "presentation mode"}
_CONSENT_STORE = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore"


def notification_reason(state: int) -> str | None:
    """Why a Windows notification state counts as busy, or None when it does not."""
    return _BUSY_NOTIFICATION_STATES.get(int(state))


class IdleDetector:
    def __init__(self, cfg: Config, clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self.clock = clock
        self._iface: str | None = None
        self._last: tuple[float, int] | None = None
        self.traffic_kBps = 0.0

    def set_interface(self, name: str) -> None:
        if name != self._iface:
            self._iface, self._last, self.traffic_kBps = name, None, 0.0

    def sample(self) -> None:
        """Update the adapter traffic rate. Call once per scheduler tick."""
        if not self._iface:
            return
        import psutil

        counters = psutil.net_io_counters(pernic=True).get(self._iface)
        if counters is None:
            return
        total = int(counters.bytes_sent + counters.bytes_recv)
        now = self.clock()
        if self._last and now > self._last[0]:
            self.traffic_kBps = max(0, total - self._last[1]) / (now - self._last[0]) / 1024
        self._last = (now, total)

    @staticmethod
    def seconds_since_input() -> float:
        if sys.platform != "win32":
            return 0.0

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return 0.0
        now = int(ctypes.windll.kernel32.GetTickCount()) & 0xFFFFFFFF
        return ((now - int(info.dwTime)) & 0xFFFFFFFF) / 1000.0

    @staticmethod
    def fullscreen_reason() -> str | None:
        if sys.platform != "win32":
            return None
        state = ctypes.c_int()
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return None
        return notification_reason(state.value)

    @staticmethod
    def call_active() -> bool:
        """Microphone or camera currently in use, which usually means a call."""
        if sys.platform != "win32":
            return False
        import winreg

        def in_use(key: Any, depth: int = 0) -> bool:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(key, i)
                except OSError:
                    return False
                i += 1
                try:
                    sub = winreg.OpenKey(key, name)
                except OSError:
                    continue
                with sub:
                    try:
                        stop = winreg.QueryValueEx(sub, "LastUsedTimeStop")[0]
                        start = winreg.QueryValueEx(sub, "LastUsedTimeStart")[0]
                        if stop == 0 and start > 0:
                            return True
                    except OSError:
                        pass
                    if depth == 0 and name == "NonPackaged" and in_use(sub, 1):
                        return True

        for capability in ("microphone", "webcam"):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{_CONSENT_STORE}\\{capability}") as root:
                    if in_use(root):
                        return True
            except OSError:
                continue
        return False

    @staticmethod
    def vpn_active() -> str | None:
        import psutil

        for name, stats in psutil.net_if_stats().items():
            lowered = name.lower()
            if stats.isup and any(h in lowered for h in _VPN_HINTS):
                return str(name)
        return None

    def switch_block_reason(self) -> str | None:
        """Reasons a switch would break live connections."""
        if self.call_active():
            return "call in progress"
        vpn = self.vpn_active()
        if vpn:
            return f"VPN active ({vpn})"
        return None

    def busy_reason(self) -> str | None:
        block = self.switch_block_reason()
        if block:
            return block
        if self.seconds_since_input() < self.cfg.idle_after_s:
            return "recent keyboard or mouse input"
        fullscreen = self.fullscreen_reason()
        if fullscreen:
            return fullscreen
        if self.traffic_kBps > self.cfg.idle_max_traffic_kBps:
            return f"adapter busy ({self.traffic_kBps:.0f} KB/s)"
        return None

    def is_idle(self) -> bool:
        return self.busy_reason() is None
