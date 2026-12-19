import ctypes

import pytest

from wifipicker import wlan_native as native
from wifipicker.wlan import WlanClient, WlanError


def _fill_ssid(ssid_struct, text: str) -> None:
    raw = text.encode("utf-8")
    ssid_struct.uSSIDLength = len(raw)
    ssid_struct.ucSSID[:len(raw)] = list(raw)


def _fill_wstr(arr, text: str) -> None:
    units = [ord(ch) for ch in text]
    arr[:len(units)] = units


def _bss_entry(ssid: str, mac, rssi: int, quality: int, freq_khz: int):
    entry = native.WLAN_BSS_ENTRY()
    _fill_ssid(entry.dot11Ssid, ssid)
    entry.dot11Bssid[:] = mac
    entry.lRssi = rssi
    entry.uLinkQuality = quality
    entry.ulChCenterFrequency = freq_khz
    return entry


def test_bssid_list_layout_matches_windows():
    assert native.sizeof(native.DOT11_BSSID_LIST) == 20
    assert native.DOT11_BSSID_LIST.BSSIDs.offset == 12
    assert native.NDIS_OBJECT_TYPE_DEFAULT == 0x80
    assert native.DOT11_BSSID_LIST_REVISION_1 == 1


@pytest.mark.parametrize("text, mac", [
    ("aa:bb:cc:dd:ee:ff", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff]),
    ("AA-BB-CC-DD-EE-01", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x01]),
    ("0a:1b:2c:3d:4e:5f", [0x0a, 0x1b, 0x2c, 0x3d, 0x4e, 0x5f]),
])
def test_parse_bssid_accepts_mac_text(text, mac):
    assert native.parse_bssid(text) == bytes(mac)


@pytest.mark.parametrize("bad", [
    "", "aa:bb:cc:dd:ee", "aa:bb:cc:dd:ee:ff:00", "gg:bb:cc:dd:ee:ff",
    "aabbccddeeff", "aa:bb:cc:dd:ee:ff\n", " aa:bb:cc:dd:ee:ff", None, 42,
])
def test_parse_bssid_rejects_invalid_values(bad):
    with pytest.raises(WlanError):
        native.parse_bssid(bad)


def test_make_bssid_list_sets_header_and_single_entry():
    result = native.make_bssid_list("AA-BB-CC-DD-EE-FF")
    assert result.Header.Type == 0x80
    assert result.Header.Revision == 1
    assert result.Header.Size == native.sizeof(native.DOT11_BSSID_LIST) == 20
    assert result.uNumOfEntries == 1 and result.uTotalNumOfEntries == 1
    assert bytes(result.BSSIDs[0]) == bytes.fromhex("aabbccddeeff")


def test_connect_parameters_target_bssid_pointer():
    params, keepalive = native.make_connect_parameters("Home", "aa:bb:cc:dd:ee:ff")
    assert params.wlanConnectionMode == native.CONNECTION_MODE_PROFILE
    assert params.strProfile == "Home" and "Home" in keepalive
    assert params.dot11BssType == native.BSS_TYPE_INFRASTRUCTURE and params.dwFlags == 0
    assert params.pDot11Ssid is None or not params.pDot11Ssid
    ptr = ctypes.cast(params.pDesiredBssidList, ctypes.POINTER(native.DOT11_BSSID_LIST))
    target = ptr.contents
    assert target.Header.Size == 20 and target.uNumOfEntries == 1
    assert bytes(target.BSSIDs[0]) == bytes.fromhex("aabbccddeeff")
    assert len(keepalive) == 3


def test_connect_parameters_without_bssid_leave_list_empty():
    params, _ = native.make_connect_parameters("Office 5G")
    assert params.strProfile == "Office 5G"
    assert params.dot11BssType == native.BSS_TYPE_ANY
    assert not params.pDesiredBssidList
    with pytest.raises(WlanError):
        native.make_connect_parameters("Home", "not-a-mac")


def test_client_capability_flags():
    assert native.NativeWlanClient.supports_bssid is True
    assert WlanClient.supports_bssid is False


def test_rate_mbps_conversion():
    assert native.rate_mbps(0) is None
    assert native.rate_mbps(1000) == 1.0
    assert native.rate_mbps(866700) == 866.7
    assert native.rate_mbps(144400) == 144.4
    assert native.rate_mbps(58500) == 58.5


def test_to_connection_includes_rates_and_signals():
    attrs = native.WLAN_CONNECTION_ATTRIBUTES()
    attrs.isState = 1
    _fill_wstr(attrs.strProfileName, "Home")
    assoc = attrs.wlanAssociationAttributes
    _fill_ssid(assoc.dot11Ssid, "Home")
    assoc.dot11Bssid[:] = [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff]
    assoc.wlanSignalQuality = 77
    assoc.ulRxRate = 866700
    assoc.ulTxRate = 780000
    attrs.wlanSecurityAttributes.dot11AuthAlgorithm = 7
    cur = native.to_connection("Wi-Fi", attrs)
    assert cur.interface == "Wi-Fi" and cur.state == "connected" and cur.connected
    assert cur.ssid == "Home" and cur.bssid == "aa:bb:cc:dd:ee:ff"
    assert cur.profile == "Home" and cur.auth == "WPA2-Personal" and cur.signal == 77
    assert cur.rx_rate_mbps == 866.7 and cur.tx_rate_mbps == 780.0

    assoc.ulRxRate = 0
    assoc.ulTxRate = 0
    cur = native.to_connection("Wi-Fi", attrs)
    assert cur.rx_rate_mbps is None and cur.tx_rate_mbps is None


def test_to_networks_reads_rssi_and_skips_unknown_ssids():
    avail = native.WLAN_AVAILABLE_NETWORK()
    _fill_ssid(avail.dot11Ssid, "Home")
    avail.dot11BssType = native.BSS_TYPE_INFRASTRUCTURE
    avail.dot11DefaultAuthAlgorithm = 7
    entries = [
        _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x01], -55, 80, 5180000),
        _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x02], 0, 40, 2437000),
        _bss_entry("Other", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x03], -70, 30, 5180000),
    ]
    [net] = native.to_networks([avail], entries)
    assert net.ssid == "Home" and net.auth == "WPA2-Personal"
    first, second = net.bsses
    assert (first.bssid, first.signal, first.channel, first.band, first.rssi_dbm) == (
        "aa:bb:cc:dd:ee:01", 80, "36", "5 GHz", -55)
    assert (second.bssid, second.signal, second.channel, second.band, second.rssi_dbm) == (
        "aa:bb:cc:dd:ee:02", 40, "6", "2.4 GHz", None)
