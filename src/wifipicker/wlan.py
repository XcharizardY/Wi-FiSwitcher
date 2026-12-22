"""Windows Wi-Fi access through netsh (fallback backend; see wlan_native for the default)."""
from __future__ import annotations

import contextlib
import inspect
import re
import socket
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from .probe import (
    interface_addresses,
    interface_online,
    open_connection,
    resolve_target,
    usable_address,
)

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


_SECURITY_RANK = {"open": 0, "legacy": 1, "personal": 2, "enterprise": 3}


def security_rank(auth: str) -> int:
    """Rank an authentication label from weakest to strongest; empty/unknown is -1."""
    text = (auth or "").strip()
    if not text:
        return -1
    kind = auth_class(text)
    a = text.upper()
    rank = _SECURITY_RANK.get(kind, 1)
    if kind in ("personal", "enterprise") and "WPA3" in a:
        rank += 1
    if "192" in a:
        rank += 1
    if kind == "open" and "OWE" in a:
        rank = 1
    return rank


def weaker_security(expected: str, actual: str) -> bool:
    """True when actual is a different security class or weaker than expected (empty = unknown)."""
    if not expected or not actual:
        return False
    if auth_class(actual) != auth_class(expected):
        return True
    return security_rank(actual) < security_rank(expected)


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
    width_mhz: int | None = None
    phy: str = ""
    max_rate_mbps: float | None = None
    vendor: str = ""
    model: str = ""
    features: tuple[str, ...] = ()
    channel_utilization: int | None = None
    station_count: int | None = None
    auth: str = ""


def bss_security_problem(profile: Profile, bss: Bss) -> bool:
    """True when this AP's security differs from or is weaker than every auth the profile accepts."""
    actual = (bss.auth or "").strip()
    if not actual or not profile.auth:
        return False
    return all(weaker_security(expected, actual) for expected in profile.auth)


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
    wanted = (bssid or "").strip().lower()
    if not wanted:
        return None
    for net in visible:
        for bss in net.bsses:
            if (bss.bssid or "").strip().lower() == wanted:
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


def _kv_lines(text: str) -> Iterator[tuple[int, str, str]]:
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


_usable_address = usable_address


def has_usable_address(interface: str) -> bool:
    ipv4, ipv6 = interface_addresses(interface)
    return bool(ipv4 or ipv6)


def has_ipv4(interface: str) -> bool:
    return bool(interface_addresses(interface)[0])


def internet_reachable(host: str = "1.1.1.1", port: int = 443, timeout: float = 1.0,
                       interface: str | None = None) -> bool:
    """Short TCP reachability check, optionally bound to one adapter."""
    if interface and host == "1.1.1.1" and port == 443:
        return interface_online(interface, timeout)
    if not interface:
        # Preserve the lightweight unbound path for callers with no adapter context.
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False
    target = resolve_target(interface)
    try:
        sock = open_connection(host, port, timeout, target)
    except OSError:
        return False
    try:
        return True
    finally:
        with contextlib.suppress(OSError):
            sock.close()


class WlanClient:
    backend = "netsh"
    supports_bssid = False

    def __init__(self, runner: Callable[[list[str]], str] = run_netsh,
                 ip_check: Callable[[str], bool] = has_usable_address,
                 sleep: Callable[[float], None] = time.sleep,
                 online_check: Callable[..., bool] | None = None,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self._run = runner
        self._ip_check = ip_check
        self._sleep = sleep
        if online_check is None:
            def _default_online(iface: str) -> bool:
                return internet_reachable(interface=iface)

            self._online_check: Callable[..., bool] = _default_online
        else:
            self._online_check = online_check
        self._monotonic = monotonic
        self._stop_check: Callable[[], bool] | None = None

    def bind_stop_checker(self, check: Callable[[], bool] | None) -> None:
        """Allow the owner to abort long connection waits during shutdown."""
        self._stop_check = check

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
        if connected:
            return connected[0]
        return items[0] if items else None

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

    def _connection_ready(self, interface: str, profile: str) -> bool:
        try:
            cur = self.current(interface)
        except WlanError:
            return False
        if not cur or not cur.connected or cur.profile != profile:
            return False
        try:
            if not self._ip_check(interface):
                return False
        except Exception:
            return False
        try:
            try:
                params = list(inspect.signature(self._online_check).parameters.values())
                accepts_interface = any(
                    p.name == "interface" or p.kind == inspect.Parameter.VAR_KEYWORD
                    or (p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                   inspect.Parameter.POSITIONAL_OR_KEYWORD)
                        and p.default is inspect.Parameter.empty)
                    for p in params)
            except (TypeError, ValueError):
                accepts_interface = True
            online = self._online_check(interface) if accepts_interface else self._online_check()
            return bool(online)
        except Exception:
            return False

    def connect(self, profile: str, interface: str, timeout: float = 20.0,
                bssid: str | None = None) -> bool:
        try:
            self._request_connect(profile, interface, bssid)
        except WlanError:
            return False
        deadline = self._monotonic() + timeout
        while self._monotonic() < deadline:
            if self._stop_check is not None:
                try:
                    if self._stop_check():
                        return False
                except Exception:
                    pass
            if self._connection_ready(interface, profile):
                return True
            self._sleep(0.5)
        return False
