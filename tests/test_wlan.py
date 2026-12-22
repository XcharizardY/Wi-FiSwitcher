import socket
from types import SimpleNamespace

import psutil
import pytest

from wifipicker import wlan as wlan_module
from wifipicker.probe import ProbeTarget
from wifipicker.wlan import (Bss, Profile, WlanClient, WlanError, _usable_address, auth_class,
                             bss_security_problem, find_bss, has_ipv4, has_usable_address,
                             internet_reachable, parse_interfaces, parse_networks,
                             parse_profile_detail, parse_profile_names, security_rank,
                             weaker_security)

INTERFACES = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wi-Fi 6 AX201 160MHz
    GUID                   : 1234
    Physical address       : aa:bb:cc:dd:ee:ff
    State                  : connected
    SSID                   : HomeNet
    AP BSSID               : 11:22:33:44:55:66
    Band                   : 5 GHz
    Network type           : Infrastructure
    Authentication         : WPA2-Personal
    Cipher                 : CCMP
    Connection mode        : Auto Connect
    Signal                 : 87%
    Profile                : HomeNet

    Hosted network status  : Not available
"""

NETWORKS = """
Interface name : Wi-Fi
There are 3 networks currently visible.

SSID 1 : HomeNet
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : 11:22:33:44:55:66
         Signal             : 87%
         Radio type         : 802.11ax
         Band               : 5 GHz
         Channel            : 36
    BSSID 2                 : 11:22:33:44:55:77
         Signal             : 40%
         Band               : 2.4 GHz
         Channel            : 6

SSID 2 : CafeFree
    Network type            : Infrastructure
    Authentication          : Open
    Encryption              : None
    BSSID 1                 : de:ad:be:ef:00:01
         Signal             : 70%

SSID 3 :
    Network type            : Infrastructure
    Authentication          : WPA3-Personal
    Encryption              : CCMP
    BSSID 1                 : de:ad:be:ef:00:02
         Signal             : 20%
"""

PROFILES = """
Profiles on interface Wi-Fi:

Group policy profiles (read only)
---------------------------------
    <None>

User profiles
-------------
    All User Profile     : HomeNet
    All User Profile     : Office 5G
"""

PROFILE = """
Profile HomeNet on interface Wi-Fi:
=======================================================================

Profile information
-------------------
    Version                : 1
    Type                   : Wireless LAN
    Name                   : HomeNet
    Control options        :
        Connection mode    : Connect automatically
        Network broadcast  : Connect only if this network is broadcasting

Connectivity settings
---------------------
    Number of SSIDs        : 1
    SSID name              : "HomeNet"
    Network type           : Infrastructure

Security settings
-----------------
    Authentication         : WPA2-Personal
    Cipher                 : CCMP
    Authentication         : WPA2-Personal
    Cipher                 : GCMP
    Security key           : Present
"""


def test_parse_interfaces():
    [cur] = parse_interfaces(INTERFACES)
    assert cur.connected and cur.ssid == "HomeNet" and cur.profile == "HomeNet"
    assert cur.bssid == "11:22:33:44:55:66" and cur.signal == 87 and cur.auth == "WPA2-Personal"
    assert cur.rx_rate_mbps is None and cur.tx_rate_mbps is None


def test_parse_networks():
    nets = parse_networks(NETWORKS)
    assert [n.ssid for n in nets] == ["HomeNet", "CafeFree", ""]
    assert nets[0].signal == 87 and len(nets[0].bsses) == 2 and nets[0].bsses[1].channel == "6"
    assert nets[0].bsses[0].band == "5 GHz" and nets[0].bsses[1].band == "2.4 GHz"
    assert nets[0].bsses[0].rssi_dbm is None  # netsh does not report dBm
    assert nets[1].auth == "Open" and auth_class(nets[1].auth) == "open"


def test_find_bss_matches_bssid_case_insensitively():
    nets = parse_networks(NETWORKS)
    assert find_bss("11:22:33:44:55:77", nets).signal == 40
    assert find_bss("11:22:33:44:55:77".upper(), nets).channel == "6"
    assert find_bss("", nets) is None and find_bss("ff:ff:ff:ff:ff:ff", nets) is None


def test_parse_profiles():
    assert parse_profile_names(PROFILES) == ["HomeNet", "Office 5G"]
    p = parse_profile_detail("HomeNet", PROFILE)
    assert p.ssid == "HomeNet" and p.auth == ("WPA2-Personal",) and p.secure
    assert p.connection_mode == "Connect automatically"


def test_runner_gets_argument_list_and_rejects_unsafe_names():
    calls = []

    def runner(args):
        calls.append(args)
        return PROFILE

    client = WlanClient(runner=runner)
    client.profile("Office 5G", "Wi-Fi")
    assert calls[-1] == ["show", "profile", "name=Office 5G", "interface=Wi-Fi"]
    assert all("key=clear" not in a for a in calls[-1])
    with pytest.raises(WlanError):
        client.profile('evil" & calc', "Wi-Fi")


def test_connect_waits_for_ip():
    state = {"n": 0}

    def runner(args):
        if args[0] == "connect":
            return "Connection request was completed successfully."
        state["n"] += 1
        return INTERFACES if state["n"] >= 2 else INTERFACES.replace("connected", "associating")

    client = WlanClient(runner=runner, ip_check=lambda iface: True, sleep=lambda s: None,
                        online_check=lambda: True)
    assert client.connect("HomeNet", "Wi-Fi", timeout=2)


def test_netsh_connect_ignores_bssid_and_reports_no_bssid_support():
    calls = []

    def runner(args):
        calls.append(args)
        if args[0] == "connect":
            return "Connection request was completed successfully."
        return INTERFACES

    client = WlanClient(runner=runner, ip_check=lambda iface: True, sleep=lambda s: None,
                        online_check=lambda: True)
    assert client.supports_bssid is False
    assert client.connect("HomeNet", "Wi-Fi", timeout=2, bssid="11:22:33:44:55:66")
    assert calls[0] == ["connect", "name=HomeNet", "interface=Wi-Fi"]
    assert all("11:22:33:44:55:66" not in a for a in calls[0])


@pytest.mark.parametrize("address", [
    "192.168.1.10", "10.0.0.5", "172.16.0.1", "8.8.8.8",
    "2606:4700:4700::1111", "2001:4860:4860::8888", "fc00::1", "fd12:3456:789a::1",
])
def test_usable_address_accepts_unicast_ipv4_and_ipv6(address):
    assert _usable_address(address)


@pytest.mark.parametrize("address", [
    "", "not-an-ip", "127.0.0.1", "169.254.1.2", "0.0.0.0", "224.0.0.1",
    "255.255.255.255", "::1", "::", "fe80::1", "fe80::1%Wi-Fi", "ff02::1",
])
def test_usable_address_rejects_unusable_addresses(address):
    assert not _usable_address(address)


def test_has_usable_address_accepts_ipv6_only_and_rejects_only_link_local(monkeypatch):
    tables = {
        "IPv6 only": [SimpleNamespace(family=socket.AF_INET6, address="fd00::5")],
        "IPv4 only": [SimpleNamespace(family=socket.AF_INET, address="192.168.1.20")],
        "unusable": [
            SimpleNamespace(family=socket.AF_INET, address="169.254.2.2"),
            SimpleNamespace(family=socket.AF_INET6, address="fe80::1"),
        ],
    }
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: tables)
    assert has_usable_address("IPv6 only") is True
    assert has_ipv4("IPv6 only") is False
    assert has_usable_address("IPv4 only") is True
    assert has_ipv4("IPv4 only") is True
    assert has_usable_address("unusable") is False
    assert has_usable_address("missing") is False

    def broken():
        raise RuntimeError("no adapter table")

    monkeypatch.setattr(psutil, "net_if_addrs", broken)
    assert has_usable_address("IPv4 only") is False
    assert has_ipv4("IPv4 only") is False


def test_internet_reachable_uses_bounded_tcp_check(monkeypatch):
    calls = []

    class Connection:
        def __init__(self, error=None):
            self.error = error

        def __enter__(self):
            if self.error:
                raise self.error
            return self

        def __exit__(self, *_exc):
            return False

    def ok(host_port, timeout):
        calls.append((host_port, timeout))
        return Connection()

    monkeypatch.setattr(socket, "create_connection", ok)
    assert internet_reachable() is True
    assert calls == [(("1.1.1.1", 443), 1.0)]

    calls.clear()
    assert internet_reachable("example.net", 8443, timeout=0.25) is True
    assert calls == [(("example.net", 8443), 0.25)]

    def refused(host_port, timeout):
        raise OSError("unreachable")

    monkeypatch.setattr(socket, "create_connection", refused)
    assert internet_reachable() is False


def _connected_runner(calls=None):
    def runner(args):
        if calls is not None:
            calls.append(args)
        if args[0] == "connect":
            return "Connection request was completed successfully."
        return INTERFACES

    return runner


def test_connect_requires_address_then_internet_reachability_and_retries():
    t = [0.0]
    slept, ip_calls, online_calls = [], [], []

    def ip_check(interface):
        ip_calls.append(interface)
        return len(ip_calls) >= 2

    def online_check():
        online_calls.append(True)
        return len(online_calls) >= 2

    def sleep(seconds):
        slept.append(seconds)
        t[0] += seconds

    client = WlanClient(runner=_connected_runner(), ip_check=ip_check, sleep=sleep,
                        online_check=online_check, monotonic=lambda: t[0])
    assert client.connect("HomeNet", "Wi-Fi", timeout=5.0) is True
    assert slept == [0.5, 0.5]
    assert len(ip_calls) == 3 and len(online_calls) == 2


def test_connect_fails_when_internet_stays_unreachable_or_check_raises():
    t = [0.0]
    online_calls, slept = [], []

    def sleep(seconds):
        slept.append(seconds)
        t[0] += seconds

    client = WlanClient(runner=_connected_runner(), ip_check=lambda _iface: True, sleep=sleep,
                        online_check=lambda: (online_calls.append(1), False)[1],
                        monotonic=lambda: t[0])
    assert client.connect("HomeNet", "Wi-Fi", timeout=1.0) is False
    assert len(online_calls) == 2 and slept == [0.5, 0.5]

    def broken_check():
        raise RuntimeError("socket layer broken")

    t[0] = 0.0
    client = WlanClient(runner=_connected_runner(), ip_check=lambda _iface: True, sleep=sleep,
                        online_check=broken_check, monotonic=lambda: t[0])
    assert client.connect("HomeNet", "Wi-Fi", timeout=1.0) is False


def test_connection_ready_rejects_wrong_profile_and_missing_address():
    client = WlanClient(runner=_connected_runner(), ip_check=lambda _iface: True,
                        online_check=lambda: True)
    call = {"profile": "Other", "ip": True}
    online_calls = []

    def current(_interface=None):
        return SimpleNamespace(connected=True, profile=call["profile"])

    client.current = current
    client._ip_check = lambda _iface: call["ip"]
    client._online_check = lambda: (online_calls.append(1), True)[1]
    assert client._connection_ready("Wi-Fi", "HomeNet") is False
    assert online_calls == []
    call["profile"] = "HomeNet"
    call["ip"] = False
    assert client._connection_ready("Wi-Fi", "HomeNet") is False
    assert online_calls == []
    call["ip"] = True
    assert client._connection_ready("Wi-Fi", "HomeNet") is True
    assert online_calls == [1]


def test_connection_ready_passes_interface_to_online_and_ip_checks():
    ip_calls, online_calls = [], []

    def ip_check(interface):
        ip_calls.append(interface)
        return True

    def online_check(interface):
        online_calls.append(interface)
        return True

    client = WlanClient(runner=_connected_runner(), ip_check=ip_check,
                        online_check=online_check)
    client.current = lambda interface=None: SimpleNamespace(connected=True, profile="HomeNet")
    assert client._connection_ready("Wi-Fi 2", "HomeNet") is True
    assert ip_calls == ["Wi-Fi 2"] and online_calls == ["Wi-Fi 2"]


def test_internet_reachable_with_interface_binds_the_selected_adapter(monkeypatch):
    calls = []
    monkeypatch.setattr(wlan_module, "interface_online",
                        lambda interface, timeout: (calls.append((interface, timeout)), True)[1])
    assert internet_reachable(timeout=0.25, interface="Wi-Fi") is True
    assert calls == [("Wi-Fi", 0.25)]

    target = ProbeTarget("Wi-Fi", ipv4="192.168.0.7")
    monkeypatch.setattr(wlan_module, "resolve_target", lambda interface: target)
    seen = []

    class Sock:
        closed = False

        def close(self):
            self.closed = True

    sock = Sock()

    def open_conn(host, port, timeout, bound):
        seen.append((host, port, timeout, bound))
        return sock

    monkeypatch.setattr(wlan_module, "open_connection", open_conn)
    assert internet_reachable("example.net", 8443, timeout=0.3, interface="Wi-Fi") is True
    assert seen == [("example.net", 8443, 0.3, target)] and sock.closed is True

    def refused(*_args):
        raise OSError("no route")

    monkeypatch.setattr(wlan_module, "open_connection", refused)
    assert internet_reachable("example.net", 8443, interface="Wi-Fi") is False


def test_bind_stop_checker_aborts_waiting_connect():
    t = [0.0]
    slept, online_calls = [], []

    def sleep(seconds):
        slept.append(seconds)
        t[0] += seconds

    client = WlanClient(runner=_connected_runner(), ip_check=lambda _iface: True, sleep=sleep,
                        online_check=lambda: (online_calls.append(1), False)[1],
                        monotonic=lambda: t[0])
    client.bind_stop_checker(lambda: t[0] >= 0.5)
    assert client.connect("HomeNet", "Wi-Fi", timeout=5.0) is False
    assert online_calls == [1] and slept == [0.5]

    t[0], slept = 0.0, []
    client.bind_stop_checker(lambda: True)
    assert client.connect("HomeNet", "Wi-Fi", timeout=5.0) is False
    assert slept == [] and len(online_calls) == 1


def test_security_ranking_and_weaker_security():
    assert security_rank("") == -1
    assert security_rank("Open") < security_rank("WPA-Personal") < security_rank("WPA2-Personal")
    assert security_rank("WPA2-Personal") < security_rank("WPA2/WPA3-Personal")
    assert security_rank("WPA2/WPA3-Personal") <= security_rank("WPA3-Personal")
    assert security_rank("WPA2-Enterprise") < security_rank("WPA3-Enterprise")
    assert security_rank("WPA3-Enterprise") < security_rank("WPA3-Enterprise 192-bit")
    assert security_rank("Open") < security_rank("OWE")
    assert not weaker_security("WPA3-Personal", "WPA3-Personal")
    assert not weaker_security("WPA2-Personal", "WPA3-Personal")
    assert not weaker_security("WPA3-Personal", "WPA2/WPA3-Personal")
    assert weaker_security("WPA3-Personal", "WPA2-Personal")
    assert weaker_security("WPA2-Personal", "Open")
    assert weaker_security("WPA2-Personal", "WPA2-Enterprise")
    assert not weaker_security("", "Open") and not weaker_security("WPA2-Personal", "")


@pytest.mark.parametrize("profile_auth, bss_auth, problem", [
    (("WPA2-Personal",), "WPA2-Personal", False),
    (("WPA2-Personal",), "WPA2/WPA3-Personal", False),
    (("WPA3-Personal",), "WPA2-Personal", True),
    (("WPA3-Personal",), "WPA2/WPA3-Personal", False),
    (("WPA2-Personal",), "Open", True),
    (("WPA2-Personal",), "", False),
    (("WPA2-Personal", "WPA3-Personal"), "WPA2-Personal", False),
    (("WPA2-Personal",), "WPA2-Enterprise", True),
])
def test_bss_security_problem(profile_auth, bss_auth, problem):
    profile = Profile("Home", "Home", profile_auth)
    assert bss_security_problem(profile, Bss("aa", 80, auth=bss_auth)) is problem
    assert bss_security_problem(Profile("Open", "Open"), Bss("aa", 80, auth="Open")) is False
