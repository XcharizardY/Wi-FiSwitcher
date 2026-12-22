"""Network quality probes bound to the Wi-Fi adapter being evaluated.

Latency, jitter, loss, captive-portal checks and optional downloads all use the
same interface-scoped transport. Binding every connection to an address that
belongs to the selected adapter prevents Ethernet, VPN or another Wi-Fi adapter
from masking a broken connection.
"""
from __future__ import annotations

import contextlib
import http.client
import inspect
import ipaddress
import itertools
import socket
import ssl
import statistics
import struct
import sys
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from . import __version__

DEFAULT_ENDPOINTS = (("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443))
DEFAULT_IPV6_ENDPOINTS = (
    ("2606:4700:4700::1111", 443),
    ("2001:4860:4860::8888", 443),
    ("2620:fe::fe", 443),
)
CAPTIVE_URL = "http://www.msftconnecttest.com/connecttest.txt"
CAPTIVE_EXPECTED = "Microsoft Connect Test"
DOWNLOAD_URL = "https://speed.cloudflare.com/__down?bytes={n}"
USER_AGENT = f"WifiPicker/{__version__}"
_IPV6_ULA = ipaddress.IPv6Network("fc00::/7")
# Winsock's IP_UNICAST_IF / IPV6_UNICAST_IF option numbers (ws2ipdef.h). CPython
# does not always expose these constants on Windows.
_IP_UNICAST_IF = 31
_IPV6_UNICAST_IF = 31


@dataclass
class ProbeResult:
    ts: float
    ok: bool
    latency_ms: float | None
    jitter_ms: float | None
    loss: float
    speed_mbps: float | None
    captive: bool
    error: str = ""

    @classmethod
    def failed(cls, error: str, ts: float | None = None) -> ProbeResult:
        return cls(ts or time.time(), False, None, None, 1.0, None, False, error)


@dataclass(frozen=True)
class ProbeTarget:
    """A socket binding target. ``interface=None`` keeps the legacy unbound mode."""

    interface: str | None = None
    ipv4: str | None = None
    ipv6: str | None = None
    ifindex: int | None = None

    @property
    def bound(self) -> bool:
        return self.interface is not None

    def family_available(self, family: int) -> bool:
        if not self.bound:
            return True
        if family == socket.AF_INET:
            return bool(self.ipv4)
        if family == socket.AF_INET6:
            return bool(self.ipv6)
        if family == socket.AF_UNSPEC:
            return bool(self.ipv4 or self.ipv6)
        return False

    def local_address(self, family: int) -> str | None:
        if family == socket.AF_INET:
            return self.ipv4
        if family == socket.AF_INET6:
            return self.ipv6
        return None


def usable_address(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(str(value).split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv4Address):
        return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified
                    or ip.is_multicast or ip.is_reserved or str(ip) == "255.255.255.255")
    return (not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast
                 or ip.is_site_local)
            and (ip.is_global or ip in _IPV6_ULA))


def interface_addresses(interface: str) -> tuple[list[str], list[str]]:
    """Return usable (IPv4, IPv6) unicast addresses configured on ``interface``."""
    try:
        import psutil

        addresses = psutil.net_if_addrs().get(interface, [])
    except Exception:
        return [], []
    v4: list[str] = []
    v6: list[tuple[bool, str]] = []
    for addr in addresses:
        value = str(getattr(addr, "address", "") or "")
        if getattr(addr, "family", None) == socket.AF_INET and usable_address(value):
            v4.append(value)
        elif getattr(addr, "family", None) == socket.AF_INET6 and usable_address(value):
            ip = ipaddress.ip_address(value.split("%", 1)[0])
            v6.append((ip.is_global, value.split("%", 1)[0]))
    v6.sort(key=lambda item: (not item[0], item[1]))
    return v4, [value for _, value in v6]


def _windows_interface_index(interface: str) -> int | None:
    """Look up an adapter index through iphlpapi when if_nametoindex is unavailable."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        iphlpapi = ctypes.WinDLL("iphlpapi.dll")
        alias_to_luid = iphlpapi.ConvertInterfaceAliasToLuid
        alias_to_luid.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_uint64)]
        alias_to_luid.restype = ctypes.c_ulong
        luid_to_index = iphlpapi.ConvertInterfaceLuidToIndex
        luid_to_index.argtypes = [ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_ulong)]
        luid_to_index.restype = ctypes.c_ulong
        luid = ctypes.c_uint64()
        if alias_to_luid(interface, ctypes.byref(luid)) != 0:
            return None
        index = ctypes.c_ulong()
        if luid_to_index(ctypes.byref(luid), ctypes.byref(index)) != 0:
            return None
        return int(index.value) or None
    except Exception:
        return None


def interface_index(interface: str) -> int | None:
    try:
        return int(socket.if_nametoindex(interface)) or None
    except (AttributeError, OSError, ValueError):
        return _windows_interface_index(interface)


def resolve_target(interface: str | None) -> ProbeTarget:
    """Resolve the usable local addresses and index for one adapter."""
    if not interface:
        return ProbeTarget()
    ipv4, ipv6 = interface_addresses(interface)
    return ProbeTarget(interface=interface, ipv4=ipv4[0] if ipv4 else None,
                       ipv6=ipv6[0] if ipv6 else None, ifindex=interface_index(interface))


def _endpoint_family(host: str, fallback: int = socket.AF_UNSPEC) -> int:
    try:
        ip = ipaddress.ip_address(str(host))
    except ValueError:
        return fallback
    return socket.AF_INET if ip.version == 4 else socket.AF_INET6


def _apply_interface(sock: socket.socket, target: ProbeTarget, family: int) -> None:
    """Bind the source address and, on Windows, constrain the outgoing interface."""
    if not target.bound:
        return
    local = target.local_address(family)
    if not local:
        raise OSError(f"{target.interface} has no usable "
                      f"{'IPv4' if family == socket.AF_INET else 'IPv6'} address")
    sock.bind((local, 0))
    if sys.platform == "win32" and target.ifindex:
        try:
            if family == socket.AF_INET:
                # IP_UNICAST_IF expects the IPv4 interface index in network byte order.
                sock.setsockopt(socket.IPPROTO_IP, getattr(socket, "IP_UNICAST_IF", _IP_UNICAST_IF),
                                struct.pack("!I", target.ifindex))
            elif family == socket.AF_INET6:
                # IPV6_UNICAST_IF expects the IPv6 interface index in host byte order.
                sock.setsockopt(socket.IPPROTO_IPV6,
                                getattr(socket, "IPV6_UNICAST_IF", _IPV6_UNICAST_IF),
                                struct.pack("=I", target.ifindex))
        except OSError:
            # The source-address binding still keeps traffic on this interface.
            pass


def open_connection(host: str, port: int, timeout: float,
                    target: ProbeTarget | None = None) -> socket.socket:
    """Open a TCP connection constrained to ``target`` and return the socket."""
    target = target or ProbeTarget()
    if target.bound and not (target.ipv4 or target.ipv6):
        raise OSError(f"{target.interface} has no usable IP address")
    families: list[int] = []
    literal_family = _endpoint_family(host)
    if not target.bound:
        families = [socket.AF_UNSPEC]
    elif literal_family != socket.AF_UNSPEC:
        families = [literal_family]
    elif target.ipv4 and target.ipv6:
        families = [socket.AF_INET, socket.AF_INET6]
    elif target.ipv4:
        families = [socket.AF_INET]
    else:
        families = [socket.AF_INET6]

    last_error: OSError | None = None
    for requested_family in families:
        if requested_family != socket.AF_UNSPEC and not target.family_available(requested_family):
            label = "IPv4" if requested_family == socket.AF_INET else "IPv6"
            last_error = OSError(f"{target.interface} has no usable {label} address")
            continue
        try:
            infos = socket.getaddrinfo(host, port, requested_family, socket.SOCK_STREAM)
        except OSError as exc:
            last_error = exc
            continue
        seen: set[tuple[int, object]] = set()
        for family, socktype, proto, _canon, sockaddr in infos:
            if not target.family_available(family):
                continue
            key = (family, sockaddr)
            if key in seen:
                continue
            seen.add(key)
            sock: socket.socket | None = None
            try:
                sock = socket.socket(family, socktype or socket.SOCK_STREAM, proto or 0)
                sock.settimeout(timeout)
                _apply_interface(sock, target, family)
                sock.connect(sockaddr)
                return sock
            except OSError as exc:
                last_error = exc
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.close()
    raise last_error or OSError(f"could not connect to {host}:{port}")


def tcp_connect_ms(host: str, port: int, timeout: float,
                   target: ProbeTarget | None = None) -> float | None:
    start = time.perf_counter()
    try:
        sock = open_connection(host, port, timeout, target)
    except OSError:
        return None
    try:
        return (time.perf_counter() - start) * 1000
    finally:
        with contextlib.suppress(OSError):
            sock.close()


def _endpoint_samples(host: str, port: int, count: int, timeout: float,
                      target: ProbeTarget | None = None) -> list[float | None]:
    samples = []
    for i in range(count):
        samples.append(tcp_connect_ms(host, port, timeout, target))
        if i < count - 1:
            time.sleep(0.05)
    return samples


def summarize(per_endpoint: list[list[float | None]]) -> tuple[float | None, float | None, float]:
    """Return (median latency, mean jitter, loss fraction)."""
    total = sum(len(s) for s in per_endpoint)
    good = [v for s in per_endpoint for v in s if v is not None]
    loss = 1.0 if total == 0 else 1 - len(good) / total
    if not good:
        return None, None, loss
    diffs = []
    for s in per_endpoint:
        vals = [v for v in s if v is not None]
        diffs += [abs(b - a) for a, b in itertools.pairwise(vals)]
    jitter = statistics.fmean(diffs) if diffs else 0.0
    return statistics.median(good), jitter, loss


def planned_endpoints(target: ProbeTarget,
                      endpoints: Sequence[tuple[str, int]] | None = None,
                      ipv6_endpoints: Sequence[tuple[str, int]] | None = None) -> list[tuple[str, int]]:
    """Choose endpoints compatible with the address families on the target."""
    v4_pool = list(endpoints if endpoints is not None else DEFAULT_ENDPOINTS)
    if not target.bound:
        return v4_pool
    if ipv6_endpoints is not None:
        v6_pool = list(ipv6_endpoints)
    elif endpoints is None:
        v6_pool = list(DEFAULT_IPV6_ENDPOINTS)
    else:
        v6_pool = []
    if not (target.ipv4 or target.ipv6):
        return []
    planned: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()

    def add(host: str, port: int) -> None:
        if (host, port) not in seen:
            seen.add((host, port))
            planned.append((host, port))

    for host, port in v4_pool:
        family = _endpoint_family(host)
        if family == socket.AF_INET and target.ipv4:
            add(host, port)
        elif family == socket.AF_UNSPEC and (target.ipv4 or target.ipv6):
            # Hostnames are resolved by open_connection and filtered to the
            # address families actually configured on the adapter.
            add(host, port)
    for host, port in v6_pool:
        family = _endpoint_family(host)
        if target.ipv6 and family in (socket.AF_INET6, socket.AF_UNSPEC):
            add(host, port)
    return planned


class _BoundHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int | None = None, *, timeout: float = 5.0,
                 target: ProbeTarget | None = None) -> None:
        super().__init__(host, port, timeout=timeout)
        self._target = target or ProbeTarget()

    def connect(self) -> None:
        self.sock = open_connection(self.host, self.port, self.timeout or 5.0, self._target)


class _BoundHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int | None = None, *, timeout: float = 5.0,
                 target: ProbeTarget | None = None) -> None:
        super().__init__(host, port, timeout=timeout)
        self._target = target or ProbeTarget()

    def connect(self) -> None:
        sock = open_connection(self.host, self.port, self.timeout or 5.0, self._target)
        context: ssl.SSLContext = self._context  # type: ignore[attr-defined]
        self.sock = context.wrap_socket(sock, server_hostname=self.host)


def _open_url(url: str, timeout: float,
              target: ProbeTarget | None) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"unsupported URL {url!r}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    cls = _BoundHTTPSConnection if parsed.scheme == "https" else _BoundHTTPConnection
    conn = cls(parsed.hostname, port, timeout=timeout, target=target)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    try:
        conn.request("GET", path, headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache",
                                           "Connection": "close"})
        resp = conn.getresponse()
    except Exception:
        conn.close()
        raise
    return conn, resp


def _follow_redirects(url: str, timeout: float, target: ProbeTarget | None,
                      max_redirects: int = 4) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse, str]:
    """Return (connection, response, final_url) after following redirects."""
    for _ in range(max_redirects + 1):
        conn, resp = _open_url(url, timeout, target)
        if resp.status in (301, 302, 303, 307, 308):
            location = resp.getheader("Location")
            if not location:
                return conn, resp, url
            conn.close()
            url = urljoin(url, location)
            continue
        return conn, resp, url
    raise OSError("too many redirects")


def reachable(host: str, port: int, timeout: float = 1.0,
              target: ProbeTarget | None = None) -> bool:
    try:
        sock = open_connection(host, port, timeout, target)
    except OSError:
        return False
    try:
        return True
    finally:
        with contextlib.suppress(OSError):
            sock.close()


def interface_online(interface: str, timeout: float = 1.0) -> bool:
    """Whether the selected adapter itself can reach an internet endpoint."""
    target = resolve_target(interface)
    if not target.bound or not (target.ipv4 or target.ipv6):
        return False
    endpoints = planned_endpoints(target)
    if not endpoints:
        return False
    # Try one endpoint per family in parallel so an IPv4 timeout does not delay IPv6.
    chosen: list[tuple[str, int]] = []
    seen_families: set[int] = set()
    for host, port in endpoints:
        family = _endpoint_family(host)
        if family not in seen_families:
            chosen.append((host, port))
            seen_families.add(family)
    if len(chosen) == 1:
        return reachable(*chosen[0], timeout=timeout, target=target)
    with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
        futures = [pool.submit(reachable, host, port, timeout, target) for host, port in chosen]
        for future in futures:
            try:
                if future.result():
                    return True
            except Exception:
                continue
    return False


def check_captive(timeout: float = 1.5, target: ProbeTarget | None = None) -> bool | None:
    """True when a portal intercepts the request, None when it could not be checked."""
    target = target or ProbeTarget()
    try:
        conn, resp, final_url = _follow_redirects(CAPTIVE_URL, timeout, target)
        try:
            body = resp.read(256).decode("ascii", "replace").strip()
            status = resp.status
        finally:
            conn.close()
    except Exception:
        return None
    if status != 200:
        return None
    return body != CAPTIVE_EXPECTED or final_url.split("#", 1)[0] != CAPTIVE_URL


def download_mbps(n_bytes: int, time_limit: float, target: ProbeTarget | None = None) -> float | None:
    target = target or ProbeTarget()
    start = time.perf_counter()
    got = 0
    try:
        conn, resp, _final = _follow_redirects(DOWNLOAD_URL.format(n=int(n_bytes)), time_limit, target)
        try:
            if resp.status != 200:
                return None
            while got < n_bytes and time.perf_counter() - start < time_limit:
                chunk = resp.read(65536)
                if not chunk:
                    break
                got += len(chunk)
        finally:
            conn.close()
    except Exception:
        pass
    elapsed = time.perf_counter() - start
    if got < 16384 or elapsed <= 0:
        return None
    return got * 8 / elapsed / 1e6


def invoke_probe(probe_fn: Callable[..., ProbeResult], *, interface: str | None = None,
                 speed_test: bool = False) -> ProbeResult:
    """Call a probe function, keeping compatibility with simple test/injected probes."""
    try:
        params = list(inspect.signature(probe_fn).parameters.values())
        accepts_interface = any(
            p.name == "interface" or p.kind == inspect.Parameter.VAR_KEYWORD
            or (p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                           inspect.Parameter.POSITIONAL_OR_KEYWORD)
                and p.default is inspect.Parameter.empty and p.name != "speed_test")
            for p in params)
    except (TypeError, ValueError):
        accepts_interface = True
    if accepts_interface:
        return probe_fn(interface=interface, speed_test=speed_test)
    return probe_fn(speed_test=speed_test)


def probe(endpoints: Sequence[tuple[str, int]] | None = None, samples: int = 3, timeout: float = 0.8,
          speed_test: bool = False, download_bytes: int = 500_000, download_limit: float = 2.0,
          interface: str | None = None,
          ipv6_endpoints: Sequence[tuple[str, int]] | None = None) -> ProbeResult:
    """Probe the selected network. Finishes in under 10 seconds."""
    ts = time.time()
    target = resolve_target(interface)
    if target.bound and not (target.ipv4 or target.ipv6):
        return ProbeResult.failed(f"{interface} has no usable IP address", ts)
    planned = planned_endpoints(target, endpoints, ipv6_endpoints)
    if not planned:
        return ProbeResult.failed("no endpoints available for this adapter", ts)
    with ThreadPoolExecutor(max_workers=len(planned) + 1) as pool:
        captive_future = pool.submit(check_captive, 1.5, target)
        futures = [pool.submit(_endpoint_samples, h, p, samples, timeout, target) for h, p in planned]
        per_endpoint = [f.result() for f in futures]
        captive = captive_future.result() is True
    latency, jitter, loss = summarize(per_endpoint)
    ok = loss < 1.0 and not captive
    speed = download_mbps(download_bytes, download_limit, target) if ok and speed_test else None
    error = "captive portal" if captive else ("no endpoint reachable" if loss >= 1.0 else "")
    return ProbeResult(ts, ok, latency, jitter, loss, speed, captive, error)
