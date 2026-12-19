"""Detects metered connections and low battery so optional test traffic can pause.

Windows connection cost comes from WinRT (queried through a short hidden PowerShell
call) and is cached per connection. Battery state comes from psutil. Anything
unknown fails open, so the scheduler keeps its normal behavior.
"""
from __future__ import annotations

import base64
import logging
import re
import subprocess
from typing import Callable

from .config import Config

log = logging.getLogger("wifipicker.conditions")

COST_REFRESH_S = 300.0

# Windows.Networking.Connectivity.NetworkCostType
COST_UNKNOWN = 0
COST_UNRESTRICTED = 1
COST_FIXED = 2
COST_VARIABLE = 3

_PS_QUERY = r"""
$ProgressPreference = 'SilentlyContinue'
[Windows.Networking.Connectivity.NetworkInformation, Windows, ContentType=WindowsRuntime] | Out-Null
$profile = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
if ($null -eq $profile) { Write-Output "none"; exit 0 }
$cost = $profile.GetConnectionCost()
Write-Output ("{0},{1},{2}" -f [int]$cost.NetworkCostType, [int]$cost.ApproachingDataLimit, [int]$cost.OverDataLimit)
"""
_COST_LINE = re.compile(r"^[\s\ufeff]*(\d+)\s*,\s*([01])\s*,\s*([01])\s*$")


def parse_cost_output(text: str) -> tuple[int, bool, bool] | None:
    """Parse ``<cost type>,<approaching limit>,<over limit>`` from the PowerShell output."""
    for line in reversed(text.splitlines()):
        match = _COST_LINE.match(line)
        if match:
            return int(match.group(1)), match.group(2) == "1", match.group(3) == "1"
    return None


def is_metered(cost_type: int, approaching: bool = False, over: bool = False) -> bool | None:
    """Map Windows cost type + data-limit flags to metered (True), free (False), or unknown (None)."""
    if approaching or over or cost_type in (COST_FIXED, COST_VARIABLE):
        return True
    if cost_type == COST_UNRESTRICTED:
        return False
    return None


def _encoded_command(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def query_connection_cost(timeout: float = 8.0) -> tuple[int, bool, bool] | None:
    """Ask Windows for the current internet profile's connection cost. None when unavailable."""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", _encoded_command(_PS_QUERY)],
            capture_output=True,
            timeout=timeout,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.debug("could not read Windows connection cost: %s", exc)
        return None
    if proc.returncode != 0:
        log.debug("connection cost query exited %s", proc.returncode)
        return None
    raw = proc.stdout or b""
    stdout = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    parsed = parse_cost_output(stdout)
    if parsed is None:
        log.debug("connection cost query returned no usable output: %r", stdout[:200])
    return parsed


def read_battery() -> tuple[bool, int | None] | None:
    """Return (on_battery, percent) from psutil, or None on desktops/errors."""
    try:
        import psutil

        battery = psutil.sensors_battery()
    except Exception as exc:  # psutil can fail on unusual power setups; treat as unknown
        log.debug("could not read battery state: %s", exc)
        return None
    if battery is None:
        return None
    percent = None if battery.percent is None else int(round(battery.percent))
    return battery.power_plugged is False, percent


class SystemConditions:
    """Decides whether optional test traffic (speed tests, idle sweeps) should pause."""

    def __init__(self, cfg: Config,
                 cost_query: Callable[[], tuple[int, bool, bool] | None] = query_connection_cost,
                 battery_query: Callable[[], tuple[bool, int | None] | None] = read_battery):
        self.cfg = cfg
        self._cost_query = cost_query
        self._battery_query = battery_query
        self._cost_key: str | None = None
        self._cost_at: float | None = None
        self._cost: bool | None = None

    def invalidate(self) -> None:
        """Forget the cached connection cost (forced check, resume, connection change)."""
        self._cost_key = None
        self._cost_at = None

    def metered(self, now: float, connection_key: str) -> bool | None:
        """Cached metered state for one connection; refreshed on key/TTL change or after invalidate."""
        if (self._cost_at is None or self._cost_key != connection_key or now < self._cost_at
                or now - self._cost_at >= COST_REFRESH_S):
            raw = self._cost_query()
            self._cost = is_metered(*raw) if raw is not None else None
            self._cost_key, self._cost_at = connection_key, now
            log.debug("connection cost for %s: %s (raw=%s)", connection_key, self._cost, raw)
        return self._cost

    def pause_reason(self, now: float, connection_key: str) -> str | None:
        """Why optional test traffic should pause right now, or None when it can run."""
        if self.cfg.avoid_metered_data and self.metered(now, connection_key) is True:
            return "metered connection"
        threshold = self.cfg.battery_pause_pct
        if threshold > 0:
            state = self._battery_query()
            if state is not None:
                on_battery, percent = state
                if on_battery and percent is not None and percent <= threshold:
                    return f"battery {percent}%"
        return None
