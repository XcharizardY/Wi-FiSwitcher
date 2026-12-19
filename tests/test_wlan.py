import pytest

from wifipicker.wlan import (WlanClient, WlanError, auth_class, parse_interfaces, parse_networks,
                             parse_profile_detail, parse_profile_names)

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
         Channel            : 36
    BSSID 2                 : 11:22:33:44:55:77
         Signal             : 40%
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


def test_parse_networks():
    nets = parse_networks(NETWORKS)
    assert [n.ssid for n in nets] == ["HomeNet", "CafeFree", ""]
    assert nets[0].signal == 87 and len(nets[0].bsses) == 2 and nets[0].bsses[1].channel == "6"
    assert nets[1].auth == "Open" and auth_class(nets[1].auth) == "open"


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

    client = WlanClient(runner=runner, ip_check=lambda iface: True, sleep=lambda s: None)
    assert client.connect("HomeNet", "Wi-Fi", timeout=2)
