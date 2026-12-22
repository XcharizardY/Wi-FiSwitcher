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


def test_visible_networks_frees_available_list_when_bss_query_fails():
    import threading

    calls = []

    class FakeApi:
        def WlanGetAvailableNetworkList(self, handle, guid, flags, reserved, out):
            calls.append("available")
            return 0

        def WlanGetNetworkBssList(self, handle, guid, ssid, bss_type, security, reserved, out):
            calls.append("bss")
            return 5

        def WlanFreeMemory(self, ptr):
            calls.append("free")

    client = native.NativeWlanClient.__new__(native.NativeWlanClient)
    client._api = FakeApi()
    client._lock = threading.RLock()
    client._handle = 1
    client._guids = {}
    client._guid = lambda interface=None: ("Wi-Fi", native.GUID())
    with pytest.raises(WlanError, match="WlanGetNetworkBssList"):
        client.visible_networks()
    assert calls == ["available", "bss", "free"]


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


def _ie(eid: int, payload: bytes = b"") -> bytes:
    return bytes([eid, len(payload)]) + payload


def _tlv(kind: int, value: bytes) -> bytes:
    return kind.to_bytes(2, "big") + len(value).to_bytes(2, "big") + value


def _wps_payload(*tlvs: bytes) -> bytes:
    return native.WPS_OUI + bytes([native.WPS_TYPE]) + b"".join(tlvs)


@pytest.mark.parametrize("freq_khz, expected", [
    (2412000, ("1", "2.4 GHz")),
    (2437000, ("6", "2.4 GHz")),
    (2462000, ("11", "2.4 GHz")),
    (2484000, ("14", "2.4 GHz")),
    (5180000, ("36", "5 GHz")),
    (5745000, ("149", "5 GHz")),
    (5140000, ("", "")),
    (5925000, ("", "6 GHz")),
    (5935000, ("2", "6 GHz")),
    (5955000, ("1", "6 GHz")),
    (5975000, ("5", "6 GHz")),
    (6115000, ("33", "6 GHz")),
    (7125000, ("235", "6 GHz")),
    (0, ("", "")),
    (None, ("", "")),
    ("not-a-frequency", ("", "")),
])
def test_channel_and_band_includes_6ghz_channel_2(freq_khz, expected):
    assert native.channel_and_band(freq_khz) == expected


def test_rate_set_masks_basic_flag_and_clamps_length():
    rates = native.WLAN_RATE_SET()
    rates.uRateSetLength = 3
    rates.usRateSet[:3] = [0x8000 | 12, 0x8000 | 2400, 0x8000 | 6]
    assert native.rate_set_max_mbps(rates) == 1200.0

    rates.uRateSetLength = 999
    rates.usRateSet[:126] = [0] * 126
    rates.usRateSet[0] = 0x8000 | 0x7FFF
    assert native.rate_set_max_mbps(rates) == 32767 * 0.5

    rates.uRateSetLength = 0
    assert native.rate_set_max_mbps(rates) is None
    assert native.rate_set_max_mbps(object()) is None


def test_iter_ies_handles_malformed_and_truncated_blobs():
    good = _ie(0, b"Home") + _ie(11, b"\x01\x02\x03")
    assert list(native.iter_ies(good)) == [(0, b"Home"), (11, b"\x01\x02\x03")]
    assert list(native.iter_ies(b"")) == []
    assert list(native.iter_ies(b"\x00")) == []
    assert list(native.iter_ies(_ie(0, b"Home") + b"\x01\xffab")) == [(0, b"Home")]
    assert list(native.iter_ies(b"\x00\x05abc")) == []


def test_parse_ies_reads_wps_features_and_bss_load():
    wps = _wps_payload(
        _tlv(0x1021, b"Acme"),
        _tlv(0x1023, b"AP9000"),
        _tlv(0x1024, b"ignored-model-number"),
    )
    blob = (
        _ie(native.EID_VENDOR_SPECIFIC, wps)
        + _ie(native.EID_RM_ENABLED_CAPABILITIES, b"\x00" * 5)
        + _ie(native.EID_MOBILITY_DOMAIN, b"\x00" * 3)
        + _ie(native.EID_EXTENDED_CAPABILITIES, b"\x00\x00\x08")
        + _ie(native.EID_BSS_LOAD, b"\x2c\x01\x80")
    )
    info = native.parse_ies(blob)
    assert info.vendor == "Acme" and info.model == "AP9000"
    assert info.features == ("802.11k", "802.11v", "802.11r")
    assert info.station_count == 300 and info.channel_utilization == 50
    assert info.width_mhz is None and info.generation == ""


def test_parse_ies_wps_fallback_truncation_and_utilization_cap():
    only_number = _wps_payload(_tlv(0x1024, b"Model-7"))
    info = native.parse_ies(_ie(native.EID_VENDOR_SPECIFIC, only_number))
    assert (info.vendor, info.model) == ("", "Model-7")

    truncated = native.WPS_OUI + bytes([native.WPS_TYPE]) + _tlv(0x1021, b"Acme") + b"\x10\x23\x00\xffbad"
    info = native.parse_ies(_ie(native.EID_VENDOR_SPECIFIC, truncated))
    assert (info.vendor, info.model) == ("Acme", "")

    other_vendor = b"\x00\x11\x22\x04" + _tlv(0x1021, b"Other")
    info = native.parse_ies(_ie(native.EID_VENDOR_SPECIFIC, other_vendor))
    assert (info.vendor, info.model) == ("", "")

    info = native.parse_ies(_ie(native.EID_BSS_LOAD, b"\x05\x00\xff")
                            + _ie(native.EID_BSS_LOAD, b"\x01"))
    assert info.station_count == 5 and info.channel_utilization == 100


def test_parse_ies_ht_vht_generation_and_width():
    ht = native.parse_ies(_ie(native.EID_HT_OPERATION, bytes([36, 0x01, 0, 0, 0, 0])))
    assert ht.width_mhz == 40 and ht.generation == "Wi-Fi 4 (802.11n)"
    ht20 = native.parse_ies(_ie(native.EID_HT_OPERATION, bytes([36, 0x00])))
    assert ht20.width_mhz == 20

    vht80 = native.parse_ies(_ie(native.EID_HT_OPERATION, bytes([36, 0]))
                             + _ie(native.EID_VHT_OPERATION, bytes([1, 0, 0])))
    assert vht80.width_mhz == 80 and vht80.generation == "Wi-Fi 5 (802.11ac)"
    vht_default = native.parse_ies(_ie(native.EID_VHT_OPERATION, bytes([0, 0, 0])))
    assert vht_default.width_mhz == 20
    vht160 = native.parse_ies(_ie(native.EID_VHT_OPERATION, bytes([2, 0, 0])))
    assert vht160.width_mhz == 160
    vht80p80 = native.parse_ies(_ie(native.EID_VHT_OPERATION, bytes([3, 0, 0])))
    assert vht80p80.width_mhz == 80


def _he_operation(width_bits: int, *, vht: bool = False, colocated: bool = False,
                  present: bool = True) -> bytes:
    params = (1 << 17) if present else 0
    if vht:
        params |= 1 << 14
    if colocated:
        params |= 1 << 15
    payload = (bytes([native.EXT_ID_HE_OPERATION]) + params.to_bytes(3, "little")
               + b"\x00" + b"\x11\x22")
    if vht:
        payload += b"\x00\x00\x00"
    if colocated:
        payload += b"\x00"
    return payload + bytes([0, width_bits, 0, 0, 0])


def test_parse_ies_he_6ghz_operation_layout_and_optional_fields():
    he_caps = _ie(native.EID_EXTENSION, bytes([native.EXT_ID_HE_CAPABILITIES]))
    info = native.parse_ies(he_caps)
    assert info.generation == "Wi-Fi 6 (802.11ax)" and info.width_mhz is None

    for vht, colocated, bits, expected in [
        (False, False, 0, 20), (False, False, 1, 40), (False, False, 2, 80),
        (False, False, 3, 160), (True, True, 2, 80), (True, False, 3, 160),
        (False, True, 1, 40),
    ]:
        payload = _he_operation(bits, vht=vht, colocated=colocated)
        info = native.parse_ies(_ie(native.EID_EXTENSION, payload))
        assert info.width_mhz == expected, (vht, colocated, bits)
        assert info.generation == "Wi-Fi 6 (802.11ax)"

    no_info = native.parse_ies(_ie(native.EID_EXTENSION, _he_operation(2, present=False)))
    assert no_info.width_mhz is None and no_info.generation == "Wi-Fi 6 (802.11ax)"
    truncated = native.parse_ies(_ie(native.EID_EXTENSION, _he_operation(2)[:-2]))
    assert truncated.width_mhz is None and native._he_6ghz_width(b"\x24") is None
    assert native._he_6ghz_width(b"\x23" + _he_operation(2)[1:]) is None


def test_parse_ies_eht_operation_and_generation():
    caps = native.parse_ies(_ie(native.EID_EXTENSION, bytes([native.EXT_ID_EHT_CAPABILITIES])))
    assert caps.generation == "Wi-Fi 7 (802.11be)" and caps.width_mhz is None

    for bits, expected in [(0, 20), (1, 40), (2, 80), (3, 160), (4, 320)]:
        payload = bytes([native.EXT_ID_EHT_OPERATION, 0x01, bits])
        info = native.parse_ies(_ie(native.EID_EXTENSION, payload))
        assert info.width_mhz == expected and info.generation == "Wi-Fi 7 (802.11be)"

    absent = bytes([native.EXT_ID_EHT_OPERATION, 0x00, 0x04])
    info = native.parse_ies(_ie(native.EID_EXTENSION, absent))
    assert info.width_mhz is None and info.generation == "Wi-Fi 7 (802.11be)"


def test_bounded_count_clamps_driver_values():
    assert native.bounded_count(5, 10) == 5
    assert native.bounded_count("7", 10) == 7
    assert native.bounded_count(999999, 10) == 10
    assert native.bounded_count(-5, 10) == 0
    assert native.bounded_count("bad", 10) == 0
    assert native.bounded_count(None, 10) == 0
    assert native.bounded_count(5, -1) == 0
    assert native.bounded_count(999999) == native.MAX_WLAN_ITEMS


def _raw_bss_list(items, *, count=None, total=None) -> bytes:
    size = native.sizeof(native.WLAN_BSS_ENTRY)
    raw = bytearray(8)
    for entry, ie_blob, ie_offset, ie_size in items:
        pos = len(raw)
        offset = size if ie_offset is None else ie_offset
        length = len(ie_blob) if ie_size is None else ie_size
        entry.ulIeOffset = offset
        entry.ulIeSize = length
        raw.extend(bytes(entry))
        if ie_offset is None and ie_size is None:
            raw.extend(ie_blob)
            while len(raw) % native.BSS_ENTRY_ALIGN:
                raw.append(0)
        else:
            if ie_offset is not None and ie_size is not None:
                raw = raw[:pos + size]
                raw.extend(ie_blob)
            while len(raw) % native.BSS_ENTRY_ALIGN:
                raw.append(0)
    final_total = len(raw) if total is None else total
    raw[0:4] = final_total.to_bytes(4, "little")
    raw[4:8] = (len(items) if count is None else count).to_bytes(4, "little")
    return bytes(raw)


def test_iter_bss_entries_walks_padded_multi_entry_buffer():
    size = native.sizeof(native.WLAN_BSS_ENTRY)
    e1 = _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x01], -50, 80, 5180000)
    e2 = _bss_entry("Office", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x02], -70, 40, 5955000)
    blob1 = _ie(0, b"Home") + _ie(255, bytes([native.EXT_ID_HE_CAPABILITIES]))
    blob2 = _ie(0, b"Office")
    raw = _raw_bss_list([(e1, blob1, None, None), (e2, blob2, None, None)])
    assert (408 - 8 - size - len(blob1)) % 8 != 0 or len(blob1) % 8 != 0
    found = list(native.iter_bss_entries(raw))
    assert len(found) == 2
    first, first_ie = found[0]
    second, second_ie = found[1]
    assert native.ssid_text(first.dot11Ssid) == "Home" and first_ie == blob1
    assert native.ssid_text(second.dot11Ssid) == "Office" and second_ie == blob2
    assert native.mac_text(second.dot11Bssid) == "aa:bb:cc:dd:ee:02"


def test_iter_bss_entries_ignores_invalid_ie_offsets_and_lengths():
    size = native.sizeof(native.WLAN_BSS_ENTRY)
    good = _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x01], -50, 80, 5180000)
    cases = [
        (5, 4),
        (size, native.MAX_IE_BLOB + 1),
        (size, 999999),
        (999999, 10),
    ]
    for offset, length in cases:
        raw = _raw_bss_list([(good, b"abcd", offset, length)])
        found = list(native.iter_bss_entries(raw))
        assert len(found) == 1, (offset, length)
        assert native.ssid_text(found[0][0].dot11Ssid) == "Home"
        assert found[0][1] == b"", (offset, length)


def test_iter_bss_entries_skips_invalid_ie_and_still_finds_next_entry():
    size = native.sizeof(native.WLAN_BSS_ENTRY)
    e1 = _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x01], -50, 80, 5180000)
    e2 = _bss_entry("Office", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x02], -70, 40, 5955000)
    raw = bytearray(8)
    e1.ulIeOffset, e1.ulIeSize = 5, 20
    raw.extend(bytes(e1))
    e2.ulIeOffset, e2.ulIeSize = size, 0
    raw.extend(bytes(e2))
    raw[0:4] = len(raw).to_bytes(4, "little")
    raw[4:8] = (2).to_bytes(4, "little")
    found = list(native.iter_bss_entries(bytes(raw)))
    assert [native.ssid_text(entry.dot11Ssid) for entry, _ in found] == ["Home", "Office"]
    assert [ie for _, ie in found] == [b"", b""]


def test_iter_bss_entries_is_bounded_by_len_total_and_count():
    size = native.sizeof(native.WLAN_BSS_ENTRY)
    entry = _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x01], -50, 80, 5180000)
    one = _raw_bss_list([(entry, _ie(0, b"Home"), None, None)])

    assert list(native.iter_bss_entries(b"")) == []
    assert list(native.iter_bss_entries(b"\x00" * 4)) == []
    assert list(native.iter_bss_entries(one[:8])) == []
    many = bytearray(one)
    many[4:8] = (10 ** 9).to_bytes(4, "little")
    assert len(list(native.iter_bss_entries(bytes(many)))) == 1
    huge = bytearray(one)
    huge[4:8] = (10 ** 9).to_bytes(4, "little")
    assert len(list(native.iter_bss_entries(bytes(huge)))) <= native.MAX_BSS_ITEMS
    short = bytearray(one)
    short[0:4] = (8 + 4).to_bytes(4, "little")
    assert list(native.iter_bss_entries(bytes(short))) == []
    assert len(list(native.iter_bss_entries(one))) == 1


def test_read_bss_buffer_copies_and_sanitizes_header():
    entry = _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x01], -50, 80, 5180000)
    raw = _raw_bss_list([(entry, _ie(0, b"Home"), None, None)])
    buf = ctypes.create_string_buffer(raw, len(raw))
    ptr = ctypes.cast(buf, ctypes.POINTER(native.WLAN_BSS_LIST))
    copied = native.read_bss_buffer(ptr)
    assert int.from_bytes(copied[0:4], "little") == len(raw)
    assert int.from_bytes(copied[4:8], "little") == 1
    assert copied[8:] == raw[8:]
    assert len(list(native.iter_bss_entries(copied))) == 1

    huge_count = bytearray(raw)
    huge_count[4:8] = (10 ** 9).to_bytes(4, "little")
    buf = ctypes.create_string_buffer(bytes(huge_count), len(huge_count))
    ptr = ctypes.cast(buf, ctypes.POINTER(native.WLAN_BSS_LIST))
    copied = native.read_bss_buffer(ptr)
    assert int.from_bytes(copied[4:8], "little") == 1


def test_read_bss_buffer_rejects_invalid_header_values():
    buf = ctypes.create_string_buffer(8)
    ptr = ctypes.cast(buf, ctypes.POINTER(native.WLAN_BSS_LIST))
    buf.raw = (7).to_bytes(4, "little") + (1).to_bytes(4, "little")
    assert native.read_bss_buffer(ptr) == b""
    buf.raw = (8).to_bytes(4, "little") + (0).to_bytes(4, "little")
    assert native.read_bss_buffer(ptr) == b""


def test_to_networks_includes_ap_metadata_and_6ghz_phyname():
    avail = native.WLAN_AVAILABLE_NETWORK()
    _fill_ssid(avail.dot11Ssid, "Home")
    avail.dot11BssType = native.BSS_TYPE_INFRASTRUCTURE
    avail.dot11DefaultAuthAlgorithm = 9
    entry = _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x01], -50, 80, 5955000)
    entry.dot11BssPhyType = 10
    entry.wlanRateSet.uRateSetLength = 2
    entry.wlanRateSet.usRateSet[:2] = [0x8000 | 1200, 0x8000 | 2400]
    wps = _wps_payload(_tlv(0x1021, b"Acme"), _tlv(0x1023, b"AP9000"))
    blob = (
        _ie(native.EID_VENDOR_SPECIFIC, wps)
        + _ie(native.EID_RM_ENABLED_CAPABILITIES, b"\x00" * 5)
        + _ie(native.EID_FAST_BSS_TRANSITION, b"\x00" * 2)
        + _ie(native.EID_BSS_LOAD, b"\x2c\x01\x80")
        + _ie(native.EID_EXTENSION, _he_operation(3))
    )
    [net] = native.to_networks([avail], [(entry, blob)])
    assert net.auth == "WPA3-Personal" and len(net.bsses) == 1
    bss = net.bsses[0]
    assert (bss.bssid, bss.signal, bss.channel, bss.band, bss.rssi_dbm) == (
        "aa:bb:cc:dd:ee:01", 80, "1", "6 GHz", -50)
    assert (bss.width_mhz, bss.phy, bss.max_rate_mbps) == (160, "Wi-Fi 6E (802.11ax)", 1200.0)
    assert (bss.vendor, bss.model) == ("Acme", "AP9000")
    assert bss.features == ("802.11k", "802.11r")
    assert (bss.channel_utilization, bss.station_count) == (50, 300)

    eht_entry = _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0x02], -40, 90, 5180000)
    eht_ie = _ie(native.EID_EXTENSION, bytes([native.EXT_ID_EHT_CAPABILITIES]))
    [net] = native.to_networks([avail], [(eht_entry, eht_ie)])
    assert net.bsses[0].phy == "Wi-Fi 7 (802.11be)" and net.bsses[0].width_mhz is None

def _suite_ie(eid: int, akm=(), *, pairwise=(4,), group=4, oui: bytes | None = None,
              version: int = 1) -> bytes:
    suite_oui = native.RSN_OUI if oui is None else oui
    body = (
        version.to_bytes(2, "little")
        + suite_oui + bytes([group])
        + len(pairwise).to_bytes(2, "little")
        + b"".join(suite_oui + bytes([p]) for p in pairwise)
        + len(akm).to_bytes(2, "little")
        + b"".join(suite_oui + bytes([a]) for a in akm)
    )
    return _ie(eid, body)


def _rsn_ie(akm=(), **kwargs) -> bytes:
    return _suite_ie(native.EID_RSN, akm, **kwargs)


def _wpa_ie(akm=()) -> bytes:
    body = (native.WPA_OUI + bytes([native.WPA_IE_TYPE])
            + (1).to_bytes(2, "little")
            + native.WPA_OUI + bytes([2])
            + (1).to_bytes(2, "little") + native.WPA_OUI + bytes([2])
            + len(akm).to_bytes(2, "little")
            + b"".join(native.WPA_OUI + bytes([a]) for a in akm))
    return _ie(native.EID_VENDOR_SPECIFIC, body)


def _avail_network(ssid: str, auth_algorithm: int):
    avail = native.WLAN_AVAILABLE_NETWORK()
    _fill_ssid(avail.dot11Ssid, ssid)
    avail.dot11BssType = native.BSS_TYPE_INFRASTRUCTURE
    avail.dot11DefaultAuthAlgorithm = auth_algorithm
    return avail


@pytest.mark.parametrize("akm, expected", [
    ([2], "WPA2-Personal"),
    ([4], "WPA2-Personal"),
    ([6], "WPA2-Personal"),
    ([8], "WPA3-Personal"),
    ([9], "WPA3-Personal"),
    ([24], "WPA3-Personal"),
    ([2, 8], "WPA2/WPA3-Personal"),
    ([1], "WPA2-Enterprise"),
    ([5], "WPA2-Enterprise"),
    ([11], "WPA3-Enterprise 192-bit"),
    ([12], "WPA3-Enterprise 192-bit"),
    ([20], "WPA3-Enterprise"),
    ([18], "OWE"),
])
def test_parse_ies_rsn_akm_classification(akm, expected):
    assert native.parse_ies(_rsn_ie(akm)).auth == expected


def test_parse_ies_vendor_wpa_open_and_unknown_security():
    assert native.parse_ies(_wpa_ie([2])).auth == "WPA-Personal"
    assert native.parse_ies(_wpa_ie([1])).auth == "WPA-Enterprise"
    open_blob = _ie(native.EID_SSID, b"Home") + _ie(native.EID_EXTENSION,
                                                   bytes([native.EXT_ID_HE_CAPABILITIES]))
    assert native.parse_ies(open_blob).auth == "Open"
    assert native.parse_ies(b"").auth == ""
    assert native.parse_ies(_ie(native.EID_RSN, b"\x01\x00" + b"\x00" * 6)).auth == ""
    assert native.parse_ies(_rsn_ie([2], version=2)).auth == ""
    unknown_oui = _rsn_ie([2], oui=b"\x00\x11\x22")
    assert native.parse_ies(unknown_oui).auth == ""
    # A valid RSN element takes precedence over a legacy WPA vendor element.
    both = _wpa_ie([2]) + _rsn_ie([8])
    assert native.parse_ies(both).auth == "WPA3-Personal"


def test_parse_ies_rejects_truncated_and_oversized_rsn_counts():
    version_group = (1).to_bytes(2, "little") + native.RSN_OUI + bytes([4])
    no_pairwise = _ie(native.EID_RSN, version_group)
    assert native.parse_ies(no_pairwise).auth == ""
    bad_pairwise = _ie(native.EID_RSN, version_group + (99).to_bytes(2, "little"))
    assert native.parse_ies(bad_pairwise).auth == ""
    pairwise = native.RSN_OUI + bytes([4])
    bad_akm = _ie(native.EID_RSN, version_group + (1).to_bytes(2, "little") + pairwise
                  + (99).to_bytes(2, "little"))
    assert native.parse_ies(bad_akm).auth == ""
    one_akm_short = _ie(native.EID_RSN, version_group + (0).to_bytes(2, "little")
                        + (1).to_bytes(2, "little") + native.RSN_OUI + bytes([2])[:-1])
    assert native.parse_ies(one_akm_short).auth == ""


def test_to_networks_sets_per_bss_auth_and_upgrades_network_auth():
    avail = _avail_network("Home", 7)
    strong = _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 1], -40, 90, 5180000)
    weak = _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 2], -30, 95, 5180000)
    [net] = native.to_networks([avail], [(strong, _rsn_ie([8])), (weak, _rsn_ie([2]))])
    assert net.auth == "WPA3-Personal"
    assert [b.auth for b in net.bsses] == ["WPA3-Personal", "WPA2-Personal"]


def test_to_networks_keeps_strongest_duplicate_available_auth_and_flags_open_bss():
    open_entry = _avail_network("Home", 1)
    secure_entry = _avail_network("Home", 7)
    [net] = native.to_networks([open_entry, secure_entry], [])
    assert net.auth == "WPA2-Personal"
    rogue = _bss_entry("Home", [0xaa, 0xbb, 0xcc, 0xdd, 0xee, 3], -35, 90, 5180000)
    [net] = native.to_networks(
        [secure_entry],
        [(rogue, _ie(native.EID_SSID, b"Home"))],
    )
    assert net.auth == "WPA2-Personal"
    assert net.bsses[0].auth == "Open"


def test_validate_struct_layout_raises_wlan_error(monkeypatch):
    monkeypatch.setitem(native.EXPECTED_SIZES, native.DOT11_BSSID_LIST, 999)
    with pytest.raises(WlanError, match="DOT11_BSSID_LIST is 20, expected 999"):
        native.validate_struct_layout()


def test_native_init_validates_layout_before_loading_dll(monkeypatch):
    monkeypatch.setitem(native.EXPECTED_SIZES, native.DOT11_BSSID_LIST, 999)
    monkeypatch.setattr(native.sys, "platform", "win32")
    monkeypatch.setattr(native.ctypes, "WinDLL", lambda *a, **k: pytest.fail("loaded DLL"))
    with pytest.raises(WlanError, match="layout mismatch"):
        native.NativeWlanClient()


def test_create_client_falls_back_to_netsh_on_layout_mismatch(monkeypatch):
    monkeypatch.setattr(native.sys, "platform", "win32")
    monkeypatch.setitem(native.EXPECTED_SIZES, native.DOT11_BSSID_LIST, 999)
    client = native.create_client()
    assert client.backend == "netsh" and client.supports_bssid is False


def test_optimized_python_imports_and_falls_back_on_layout_mismatch():
    import os
    import subprocess
    import sys
    from pathlib import Path

    source = str(Path(__file__).resolve().parents[1] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = source
    code = (
        "import sys\n"
        "from wifipicker import wlan_native as n\n"
        "n.sys.platform = 'win32'\n"
        "n.EXPECTED_SIZES[n.DOT11_BSSID_LIST] = 999\n"
        "print(n.create_client().backend)\n"
    )
    result = subprocess.run([sys.executable, "-O", "-c", code], capture_output=True, text=True,
                            env=env, timeout=60, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "netsh"
