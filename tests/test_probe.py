import socket
import struct
from types import SimpleNamespace
from typing import ClassVar

import psutil
import pytest

from wifipicker import __version__
from wifipicker import probe as probe_module
from wifipicker.probe import (
    ProbeTarget,
    check_captive,
    download_mbps,
    interface_addresses,
    interface_index,
    interface_online,
    invoke_probe,
    open_connection,
    planned_endpoints,
    probe,
    resolve_target,
    summarize,
    tcp_connect_ms,
)


def test_user_agent_matches_package_version():
    assert f"WifiPicker/{__version__}" == probe_module.USER_AGENT


class FakeSocket:
    instances: ClassVar[list["FakeSocket"]] = []

    def __init__(self, family=socket.AF_INET, socktype=socket.SOCK_STREAM, proto=0,
                 fail_connect=False):
        self.family, self.socktype, self.proto = family, socktype, proto
        self.fail_connect = fail_connect
        self.bound: list = []
        self.options: list = []
        self.connected: list = []
        self.timeout = None
        self.closed = False
        FakeSocket.instances.append(self)

    def settimeout(self, timeout):
        self.timeout = timeout

    def bind(self, address):
        self.bound.append(address)

    def setsockopt(self, level, option, value):
        self.options.append((level, option, value))

    def connect(self, address):
        if self.fail_connect:
            raise OSError("connection refused")
        self.connected.append(address)

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _reset_fake_sockets():
    FakeSocket.instances = []
    yield
    FakeSocket.instances = []


def _addr_info(family, address, port=443):
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port))


def test_interface_addresses_filters_usable_and_prefers_global_ipv6(monkeypatch):
    table = {
        "Wi-Fi": [
            SimpleNamespace(family=socket.AF_LINK, address="00-11-22-33-44-55"),
            SimpleNamespace(family=socket.AF_INET, address="169.254.1.2"),
            SimpleNamespace(family=socket.AF_INET, address="192.168.0.5"),
            SimpleNamespace(family=socket.AF_INET6, address="fe80::1%Wi-Fi"),
            SimpleNamespace(family=socket.AF_INET6, address="fd00::5"),
            SimpleNamespace(family=socket.AF_INET6, address="2606:4700:4700::1111"),
            SimpleNamespace(family=socket.AF_INET6, address="2001:4860:4860::8888"),
            SimpleNamespace(family=socket.AF_INET6, address="2001:db8::1"),
        ],
    }
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: table)
    v4, v6 = interface_addresses("Wi-Fi")
    assert v4 == ["192.168.0.5"]
    assert v6 == ["2001:4860:4860::8888", "2606:4700:4700::1111", "fd00::5"]
    assert interface_addresses("missing") == ([], [])


def test_interface_index_uses_socket_then_windows_fallback(monkeypatch):
    monkeypatch.setattr(probe_module.socket, "if_nametoindex", lambda name: 12)
    assert interface_index("Wi-Fi") == 12

    def no_socket_name(name):
        raise OSError("no such device")

    monkeypatch.setattr(probe_module.socket, "if_nametoindex", no_socket_name)
    monkeypatch.setattr(probe_module, "_windows_interface_index", lambda name: 17)
    assert interface_index("Wi-Fi") == 17

    monkeypatch.setattr(probe_module, "_windows_interface_index", lambda name: None)
    assert interface_index("Wi-Fi") is None


def test_resolve_target_collects_addresses_and_index(monkeypatch):
    monkeypatch.setattr(probe_module, "interface_addresses", lambda name: (["10.0.0.2"], ["fd00::2"]))
    monkeypatch.setattr(probe_module, "interface_index", lambda name: 9)
    target = resolve_target("Wi-Fi")
    assert target == ProbeTarget("Wi-Fi", "10.0.0.2", "fd00::2", 9)
    assert target.bound and target.family_available(socket.AF_INET)
    assert target.family_available(socket.AF_INET6) and target.family_available(socket.AF_UNSPEC)
    assert resolve_target(None) == ProbeTarget()
    assert ProbeTarget().family_available(socket.AF_INET)


def test_planned_endpoints_filters_families_and_keeps_hostnames():
    v4_only = ProbeTarget("Wi-Fi", ipv4="192.168.0.2")
    v6_only = ProbeTarget("Wi-Fi", ipv6="fd00::2")
    both = ProbeTarget("Wi-Fi", ipv4="192.168.0.2", ipv6="fd00::2")
    none = ProbeTarget("Wi-Fi")
    v4 = [("1.1.1.1", 443), ("host.example", 443)]
    v6 = [("2606:4700:4700::1111", 443), ("v6.example", 443)]

    assert planned_endpoints(ProbeTarget(), v4, v6) == v4
    assert planned_endpoints(v4_only, v4, v6) == [("1.1.1.1", 443), ("host.example", 443)]
    assert planned_endpoints(v6_only, v4, v6) == [("host.example", 443), ("2606:4700:4700::1111", 443), ("v6.example", 443)]
    assert planned_endpoints(both, v4, v6) == v4 + v6
    assert planned_endpoints(none, v4, v6) == []
    # Defaults include IPv6 endpoints only when no explicit IPv4 pool was supplied.
    assert [h for h, _ in planned_endpoints(v6_only)] == [h for h, _ in probe_module.DEFAULT_IPV6_ENDPOINTS]
    assert [h for h, _ in planned_endpoints(v6_only, [("host.example", 443)])] == ["host.example"]


def test_open_connection_fails_closed_without_a_usable_address(monkeypatch):
    def no_socket(*args, **kwargs):
        raise AssertionError("a socket must not be created for an unbound adapter")

    monkeypatch.setattr(probe_module.socket, "socket", no_socket)
    with pytest.raises(OSError, match="no usable IP address"):
        open_connection("1.1.1.1", 443, 1.0, ProbeTarget("Wi-Fi"))
    with pytest.raises(OSError, match="no usable IPv6 address"):
        open_connection("2606:4700:4700::1111", 443, 1.0, ProbeTarget("Wi-Fi", ipv4="10.0.0.2"))


def test_open_connection_binds_source_and_windows_interface(monkeypatch):
    monkeypatch.setattr(probe_module.sys, "platform", "win32")
    created = []

    def make_socket(family, socktype, proto):
        sock = FakeSocket(family, socktype, proto)
        created.append(sock)
        return sock

    monkeypatch.setattr(probe_module.socket, "socket", make_socket)

    def getaddrinfo(host, port, family, socktype):
        if family == socket.AF_INET6:
            return [_addr_info(socket.AF_INET6, "2606:4700:4700::1111")]
        return [_addr_info(socket.AF_INET, "1.1.1.1")]

    monkeypatch.setattr(probe_module.socket, "getaddrinfo", getaddrinfo)
    target = ProbeTarget("Wi-Fi", ipv4="192.168.0.7", ifindex=17)
    sock = open_connection("1.1.1.1", 443, 2.5, target)
    assert sock is created[0]
    assert sock.bound == [("192.168.0.7", 0)]
    assert sock.timeout == 2.5
    assert sock.connected == [("1.1.1.1", 443)]
    assert sock.options == [(socket.IPPROTO_IP, 31, struct.pack("!I", 17))]

    target6 = ProbeTarget("Wi-Fi", ipv6="fd00::5", ifindex=23)
    sock6 = open_connection("2606:4700:4700::1111", 443, 1.0, target6)
    assert sock6.bound == [("fd00::5", 0)]
    assert sock6.options == [(socket.IPPROTO_IPV6, 31, struct.pack("=I", 23))]


def test_open_connection_resolves_hostnames_only_for_available_families(monkeypatch):
    calls = []

    def getaddrinfo(host, port, family, socktype):
        calls.append((host, port, family, socktype))
        if family == socket.AF_INET6:
            return [_addr_info(socket.AF_INET6, "fd00::10", port)]
        return [_addr_info(socket.AF_INET, "192.168.0.10", port)]

    monkeypatch.setattr(probe_module.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(probe_module.socket, "socket",
                        lambda family, socktype, proto: FakeSocket(family, socktype, proto))
    target = ProbeTarget("Wi-Fi", ipv6="fd00::5")
    sock = open_connection("example.test", 8443, 1.0, target)
    assert calls == [("example.test", 8443, socket.AF_INET6, socket.SOCK_STREAM)]
    assert sock.family == socket.AF_INET6 and sock.bound == [("fd00::5", 0)]
    assert sock.connected == [("fd00::10", 8443)]


def test_open_connection_unbound_keeps_legacy_dual_stack_behavior(monkeypatch):
    calls = []

    def getaddrinfo(host, port, family, socktype):
        calls.append(family)
        return [_addr_info(socket.AF_INET, "1.1.1.1")]

    monkeypatch.setattr(probe_module.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(probe_module.socket, "socket",
                        lambda family, socktype, proto: FakeSocket(family, socktype, proto))
    sock = open_connection("1.1.1.1", 443, 1.0, None)
    assert calls == [socket.AF_UNSPEC]
    assert sock.bound == [] and sock.options == []


def test_open_connection_tries_next_address_and_reports_last_error(monkeypatch):
    created = []

    def make_socket(family, socktype, proto):
        sock = FakeSocket(family, socktype, proto, fail_connect=not created)
        created.append(sock)
        return sock

    infos = [
        _addr_info(socket.AF_INET, "192.168.0.10"),
        _addr_info(socket.AF_INET, "192.168.0.11"),
    ]
    monkeypatch.setattr(probe_module.socket, "getaddrinfo", lambda *args: infos)
    monkeypatch.setattr(probe_module.socket, "socket", make_socket)
    target = ProbeTarget("Wi-Fi", ipv4="192.168.0.7")
    sock = open_connection("host.example", 443, 1.0, target)
    assert len(created) == 2 and created[0].closed is True
    assert sock is created[1] and sock.connected == [("192.168.0.11", 443)]

    def always_fail(family, socktype, proto):
        sock = FakeSocket(family, socktype, proto, fail_connect=True)
        created.append(sock)
        return sock

    monkeypatch.setattr(probe_module.socket, "socket", always_fail)
    with pytest.raises(OSError, match="connection refused"):
        open_connection("host.example", 443, 1.0, target)


def test_tcp_connect_ms_closes_and_handles_errors(monkeypatch):
    closed = []

    class Sock:
        def close(self):
            closed.append(True)

    monkeypatch.setattr(probe_module, "open_connection", lambda *args: Sock())
    value = tcp_connect_ms("1.1.1.1", 443, 1.0)
    assert value is not None and value >= 0 and closed == [True]

    def failed(*args):
        raise OSError("unreachable")

    monkeypatch.setattr(probe_module, "open_connection", failed)
    assert tcp_connect_ms("1.1.1.1", 443, 1.0) is None


def test_interface_online_probes_one_endpoint_per_family_on_the_bound_adapter(monkeypatch):
    target = ProbeTarget("Wi-Fi", ipv4="192.168.0.7", ipv6="fd00::7", ifindex=17)
    monkeypatch.setattr(probe_module, "resolve_target", lambda interface: target)
    calls = []

    def fake_reachable(host, port, timeout=1.0, target=None):
        calls.append((host, port, timeout, target))
        return host == "2606:4700:4700::1111"

    monkeypatch.setattr(probe_module, "reachable", fake_reachable)
    assert interface_online("Wi-Fi", timeout=0.25) is True
    assert len(calls) == 2
    assert {host for host, *_ in calls} == {"1.1.1.1", "2606:4700:4700::1111"}
    assert all(call[2] == 0.25 and call[3] is target for call in calls)

    calls.clear()
    monkeypatch.setattr(probe_module, "resolve_target",
                        lambda interface: ProbeTarget("Wi-Fi"))
    assert interface_online("Wi-Fi") is False and calls == []


def test_summarize_handles_missing_samples():
    assert summarize([[]]) == (None, None, 1.0)
    assert summarize([[10.0, 14.0], [20.0, None]]) == (14.0, 4.0, 0.25)


class FakeResponse:
    def __init__(self, status=200, body=b"Microsoft Connect Test", headers=None):
        self.status = status
        self.body = body
        self.headers = headers or {}

    def read(self, amount):
        return self.body[:amount]

    def getheader(self, name):
        return self.headers.get(name)


class FakeConnection:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


@pytest.mark.parametrize("status,body,final_url,expected", [
    (200, b"Microsoft Connect Test", probe_module.CAPTIVE_URL, False),
    (200, b"<html>login</html>", probe_module.CAPTIVE_URL, True),
    (200, b"Microsoft Connect Test", "http://portal.example/login", True),
    (503, b"Microsoft Connect Test", probe_module.CAPTIVE_URL, None),
])
def test_check_captive_uses_bound_transport(monkeypatch, status, body, final_url, expected):
    target = ProbeTarget("Wi-Fi", ipv4="192.168.0.7")
    seen = []

    def follow_redirects(url, timeout, target_arg, max_redirects=4):
        seen.append((url, timeout, target_arg))
        return FakeConnection(), FakeResponse(status, body), final_url

    monkeypatch.setattr(probe_module, "_follow_redirects", follow_redirects)
    assert check_captive(1.25, target) is expected
    assert seen == [(probe_module.CAPTIVE_URL, 1.25, target)]

    def broken(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(probe_module, "_follow_redirects", broken)
    assert check_captive(1.0, target) is None


def test_download_mbps_uses_bound_transport(monkeypatch):
    target = ProbeTarget("Wi-Fi", ipv6="fd00::7")
    seen = []

    class ChunkResponse(FakeResponse):
        def __init__(self):
            super().__init__(status=200)
            self.chunks = [b"x" * 100_000, b""]

        def read(self, amount):
            return self.chunks.pop(0) if self.chunks else b""

    def follow_redirects(url, timeout, target_arg, max_redirects=4):
        seen.append((url, timeout, target_arg))
        return FakeConnection(), ChunkResponse(), url

    monkeypatch.setattr(probe_module, "_follow_redirects", follow_redirects)
    speed = download_mbps(100_000, 5.0, target)
    assert speed is not None and speed > 0
    assert len(seen) == 1 and seen[0][0].startswith(probe_module.DOWNLOAD_URL.split("{")[0])
    assert seen[0][2] is target


def test_probe_fails_closed_when_adapter_has_no_address(monkeypatch):
    monkeypatch.setattr(probe_module, "resolve_target", lambda interface: ProbeTarget(interface))
    result = probe(interface="Wi-Fi")
    assert not result.ok and result.loss == 1.0
    assert result.error == "Wi-Fi has no usable IP address"


def test_probe_runs_latency_captive_and_speed_on_the_bound_target(monkeypatch):
    target = ProbeTarget("Wi-Fi", ipv6="fd00::7", ifindex=17)
    monkeypatch.setattr(probe_module, "resolve_target", lambda interface: target)
    endpoint_calls, captive_calls, download_calls = [], [], []

    def endpoint_samples(host, port, count, timeout, target=None):
        endpoint_calls.append((host, port, count, timeout, target))
        return [10.0, 12.0, 14.0]

    def check(timeout, target=None):
        captive_calls.append((timeout, target))
        return False

    def download(n_bytes, seconds, target=None):
        download_calls.append((n_bytes, seconds, target))
        return 42.5

    monkeypatch.setattr(probe_module, "_endpoint_samples", endpoint_samples)
    monkeypatch.setattr(probe_module, "check_captive", check)
    monkeypatch.setattr(probe_module, "download_mbps", download)
    result = probe(speed_test=True, interface="Wi-Fi", samples=1, timeout=0.2)
    assert result.ok and result.captive is False and result.error == ""
    assert result.latency_ms == 12.0 and abs(result.jitter_ms - 2.0) < 1e-9
    assert result.loss == 0.0 and result.speed_mbps == 42.5
    assert {call[0] for call in endpoint_calls} == {h for h, _ in probe_module.DEFAULT_IPV6_ENDPOINTS}
    assert all(call[4] is target for call in endpoint_calls)
    assert captive_calls == [(1.5, target)]
    assert len(download_calls) == 1 and download_calls[0][2] is target

    download_calls.clear()
    result = probe(speed_test=False, interface="Wi-Fi", samples=1, timeout=0.2)
    assert result.ok and result.speed_mbps is None and download_calls == []


def test_invoke_probe_supports_bound_and_legacy_callbacks():
    calls = []

    def bound(interface=None, speed_test=False):
        calls.append(("bound", interface, speed_test))
        return probe_module.ProbeResult.failed("x")

    def legacy(speed_test=False):
        calls.append(("legacy", speed_test))
        return probe_module.ProbeResult.failed("x")

    invoke_probe(bound, interface="Wi-Fi", speed_test=True)
    invoke_probe(legacy, interface="Wi-Fi", speed_test=True)
    assert calls == [("bound", "Wi-Fi", True), ("legacy", True)]
