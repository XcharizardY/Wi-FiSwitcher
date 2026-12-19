"""Windows Wi-Fi access through netsh (fallback backend; see wlan_native for the default).

Every call uses an argument list (never a shell string) and a timeout.
SSIDs, profile names and netsh output are treated as untrusted input.
Wi-Fi passwords are never requested (no ``key=clear``).
"""
from __future__ import annotations

import re
import socket
import subprocess
import time
from dataclasses import dataclass, field
from typing import Callable

NETSH_TIMEOUT_S = 10
_KV = re.compile(r"^\s*([^:]+?)\s*:\s?(.*?)\s*$")
_SSID_KEY = re.compile(r"^SSID \d+$")
_BSSID_KEY = re.compile(r"^BSSID \d+$")


class WlanError(RuntimeError):
    pass


def auth_class(auth: str) -> str:
    """Group an authentication label into open / personal / enterprise / legacy."""
    a = auth.upper()
    if "ENTERPRISE" in a or "802.1X" in a:
        return "enterprise"
    if "WPA2" in a or "WPA3" in a:
        return "personal"
    if "OPEN" in a or "OWE" in a:
        return "open"
    return "legacy"


def is_secure_auth(auth: str) -> bool:
    a = auth.upper()
    return "WPA2" in a or "WPA3" in a


@dataclass(frozen=True)
class Profile:
    name: str
    ssid: str
    auth: tuple[str, ...] = ()
    connection_mode: str = ""

    @property
    def secure(self) -> bool:
        return bool(self.auth) and all(is_secure_auth(a) for a in self.auth)


@dataclass
class Bss:
    bssid: str
    signal: int | None = None
    channel: str = ""
    band: str = ""
    rssi_dbm: int | None = None


@dataclass
class VisibleNetwork:
    ssid: str
    auth: str = ""
    encryption: str = ""
    bsses: list[Bss] = field(default_factory=list)

    @property
    def signal(self) -> int | None:
        values = [b.signal for b in self.bsses if b.signal is not None]
        return max(values) if values else None


@dataclass
class CurrentConnection:
    interface: str
    state: str = ""
    ssid: str = ""
    bssid: str = ""
    auth: str = ""
    signal: int | None = None
    profile: str = ""
    rx_rate_mbps: float | None = None
    tx_rate_mbps: float | None = None

    @property
    def connected(self) -> bool:
        return self.state == "connected"


def find_bss(bssid: str, visible: list[VisibleNetwork]) -> Bss | None:
    """Return the visible access point with this BSSID (case-insensitive), or None."""
    wanted = (bssid or "").lower()
    if not wanted:
        return None
    for net in visible:
        for bss in net.bsses:
            if bss.bssid.lower() == wanted:
                return bss
    return None


def _decode(data: bytes) -> str:
    for encoding in ("oem", "mbcs", "utf-8"):
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def _safe_arg(value: str) -> str:
    if not value or len(value) > 256 or '"' in value or any(ord(c) < 32 for c in value):
        raise WlanError("Refusing an unsafe profile or interface name")
    return value


def run_netsh(args: list[str], timeout: float = NETSH_TIMEOUT_S) -> str:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["netsh", "wlan", *args],
            capture_output=True,
            timeout=timeout,
            shell=False,
            creationflags=flags,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise WlanError(f"netsh {args[0]} failed: {exc}") from exc
    out = _decode(proc.stdout)
    if proc.returncode != 0:
        raise WlanError(f"netsh {' '.join(args[:2])} exited {proc.returncode}: {out.strip()[:200]}")
    return out


def _pct(value: str) -> int | None:
    m = re.search(r"(\d+)", value)
    return int(m.group(1)) if m else None


def _kv_lines(text: str):
    for line in text.splitlines():
        m = _KV.match(line)
        if m:
            yield len(line) - len(line.lstrip()), m.group(1), m.group(2)


def parse_interfaces(text: str) -> list[CurrentConnection]:
    result: list[CurrentConnection] = []
    cur: CurrentConnection | None = None
    for _, key, value in _kv_lines(text):
        k = key.lower()
        if k == "name":
            cur = CurrentConnection(interface=value)
            result.append(cur)
        elif cur is None:
            continue
        elif k == "state":
            cur.state = value.lower()
        elif k == "ssid":
            cur.ssid = value
        elif k in ("bssid", "ap bssid"):
            cur.bssid = value.lower()
        elif k == "authentication":
            cur.auth = value
        elif k == "signal":
            cur.signal = _pct(value)
        elif k == "profile":
            cur.profile = value
    return result


def parse_networks(text: str) -> list[VisibleNetwork]:
    nets: list[VisibleNetwork] = []
    net: VisibleNetwork | None = None
    bss: Bss | None = None
    for _, key, value in _kv_lines(text):
        if _SSID_KEY.match(key):
            net = VisibleNetwork(ssid=value)
            nets.append(net)
            bss = None
        elif net is None:
            continue
        elif _BSSID_KEY.match(key):
            bss = Bss(bssid=value.lower())
            net.bsses.append(bss)
        elif key == "Authentication":
            net.auth = value
        elif key == "Encryption":
            net.encryption = value
        elif key == "Signal" and bss is not None:
            bss.signal = _pct(value)
        elif key == "Channel" and bss is not None:
            bss.channel = value
        elif key == "Band" and bss is not None:
            bss.band = value
    return nets


def parse_profile_names(text: str) -> list[str]:
    return [v for indent, _, v in _kv_lines(text) if indent > 0 and v and v != "<None>"]


def parse_profile_detail(name: str, text: str) -> Profile:
    ssid, mode, auths = name, "", []
    for _, key, value in _kv_lines(text):
        if key == "SSID name":
            ssid = value.strip('"')
        elif key == "Authentication" and value not in auths:
            auths.append(value)
        elif key == "Connection mode":
            mode = value
    return Profile(name=name, ssid=ssid, auth=tuple(auths), connection_mode=mode)


def has_ipv4(interface: str) -> bool:
    import psutil

    for addr in psutil.net_if_addrs().get(interface, []):
        if addr.family == socket.AF_INET and not addr.address.startswith("169.254."):
            return True
    return False


class WlanClient:
    backend = "netsh"
    supports_bssid = False

    def __init__(self, runner: Callable[[list[str]], str] = run_netsh,
                 ip_check: Callable[[str], bool] = has_ipv4, sleep=time.sleep):
        self._run = runner
        self._ip_check = ip_check
        self._sleep = sleep

    @staticmethod
    def _iface_arg(interface: str | None) -> list[str]:
        return [f"interface={_safe_arg(interface)}"] if interface else []

    def interfaces(self) -> list[CurrentConnection]:
        return parse_interfaces(self._run(["show", "interfaces"]))

    def current(self, interface: str | None = None) -> CurrentConnection | None:
        items = self.interfaces()
        if interface:
            items = [i for i in items if i.interface == interface]
        connected = [i for i in items if i.connected]
        return (connected or items or [None])[0]

    def profile_names(self, interface: str | None = None) -> list[str]:
        return parse_profile_names(self._run(["show", "profiles", *self._iface_arg(interface)]))

    def profile(self, name: str, interface: str | None = None) -> Profile:
        text = self._run(["show", "profile", f"name={_safe_arg(name)}", *self._iface_arg(interface)])
        return parse_profile_detail(name, text)

    def profiles(self, interface: str | None = None) -> list[Profile]:
        """Saved profiles in Windows preference order."""
        result = []
        for name in self.profile_names(interface):
            try:
                result.append(self.profile(name, interface))
            except WlanError:
                continue
        return result

    def visible_networks(self, interface: str | None = None) -> list[VisibleNetwork]:
        """Networks Windows already sees. Does not connect to anything."""
        return parse_networks(self._run(["show", "networks", "mode=bssid", *self._iface_arg(interface)]))

    def recover(self) -> None:
        """Reset backend state after an error (netsh keeps no state, so nothing to do)."""

    def _request_connect(self, profile: str, interface: str, bssid: str | None = None) -> None:
        # netsh cannot target a single access point, so bssid is ignored here.
        self._run(["connect", f"name={_safe_arg(profile)}", *self._iface_arg(interface)])

    def connect(self, profile: str, interface: str, timeout: float = 20.0,
                bssid: str | None = None) -> bool:
        """Connect to a saved profile and wait until it has an IPv4 address."""
        try:
            self._request_connect(profile, interface, bssid)
        except WlanError:
            return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                cur = self.current(interface)
            except WlanError:
                cur = None
            if cur and cur.connected and cur.profile == profile and self._ip_check(interface):
                return True
            self._sleep(0.5)
        return False
