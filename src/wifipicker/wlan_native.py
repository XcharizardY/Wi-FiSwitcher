"""Windows Native Wifi API (wlanapi.dll) backend."""
from __future__ import annotations

import ctypes
import logging
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
from ctypes import (
    POINTER,
    Structure,
    byref,
    c_int32,
    c_size_t,
    c_ubyte,
    c_uint16,
    c_uint32,
    c_uint64,
    c_void_p,
    c_wchar_p,
    sizeof,
)
from dataclasses import dataclass

from .wlan import (
    Bss,
    CurrentConnection,
    Profile,
    VisibleNetwork,
    WlanClient,
    WlanError,
    _safe_arg,
    has_usable_address,
    security_rank,
)

log = logging.getLogger("wifipicker.wlan")

DWORD = ULONG = BOOL = c_uint32
WCHAR256 = c_uint16 * 256

ERROR_INVALID_STATE = 5023
OPCODE_CURRENT_CONNECTION = 7
BSS_TYPE_INFRASTRUCTURE = 1
BSS_TYPE_ANY = 3
CONNECTION_MODE_PROFILE = 0
NDIS_OBJECT_TYPE_DEFAULT = 0x80
DOT11_BSSID_LIST_REVISION_1 = 1
_MAC_RE = re.compile(r"^[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}$")

INTERFACE_STATES = {0: "not ready", 1: "connected", 2: "ad hoc", 3: "disconnecting", 4: "disconnected",
                    5: "associating", 6: "discovering", 7: "authenticating"}

AUTH_ALGORITHMS = {1: "Open", 2: "Shared", 3: "WPA-Enterprise", 4: "WPA-Personal", 5: "WPA-None",
                   6: "WPA2-Enterprise", 7: "WPA2-Personal", 8: "WPA3-Enterprise 192-bit",
                   9: "WPA3-Personal", 10: "OWE", 11: "WPA3-Enterprise"}

PROFILE_AUTH = {"open": "Open", "shared": "Shared", "wpa": "WPA-Enterprise", "wpapsk": "WPA-Personal",
                "wpa2": "WPA2-Enterprise", "wpa2psk": "WPA2-Personal", "wpa3": "WPA3-Enterprise 192-bit",
                "wpa3ent192": "WPA3-Enterprise 192-bit", "wpa3ent": "WPA3-Enterprise",
                "wpa3sae": "WPA3-Personal", "owe": "OWE"}

PHY_LABELS = {
    1: "FHSS", 2: "DSSS", 3: "IR", 4: "802.11a (OFDM)", 5: "802.11b (HR-DSSS)", 6: "802.11g (ERP)",
    7: "Wi-Fi 4 (802.11n)", 8: "Wi-Fi 5 (802.11ac)", 9: "802.11ad (DMG)",
    10: "Wi-Fi 6 (802.11ax)", 11: "Wi-Fi 7 (802.11be)",
}
EID_SSID = 0
EID_BSS_LOAD = 11
EID_RSN = 48
EID_MOBILITY_DOMAIN = 54
EID_FAST_BSS_TRANSITION = 55
EID_HT_OPERATION = 61
EID_RM_ENABLED_CAPABILITIES = 70
EID_EXTENDED_CAPABILITIES = 127
EID_VHT_OPERATION = 192
EID_VENDOR_SPECIFIC = 221
EID_EXTENSION = 255
EXT_ID_HE_CAPABILITIES = 35
EXT_ID_HE_OPERATION = 36
EXT_ID_EHT_OPERATION = 106
EXT_ID_EHT_CAPABILITIES = 108
WPS_OUI = b"\x00\x50\xf2"
WPS_TYPE = 4
WPA_OUI = b"\x00\x50\xf2"
WPA_IE_TYPE = 1
RSN_OUI = b"\x00\x0f\xac"
AKM_ENTERPRISE = frozenset({1, 3, 5, 11, 12, 13, 14, 15, 16, 17, 20, 21})
AKM_PSK = frozenset({2, 4, 6})
AKM_SAE = frozenset({8, 9, 24, 25})
AKM_OWE = frozenset({18, 19})
AKM_ENTERPRISE_WPA3 = frozenset({11, 12, 13, 15, 17, 20, 21})
AKM_ENTERPRISE_192 = frozenset({11, 12})
MAX_IE_BLOB = 2324
BSS_ENTRY_ALIGN = 8
MAX_BSS_ITEMS = 1024
MAX_BSS_BUFFER = 16 * 1024 * 1024
MAX_WLAN_ITEMS = 4096


class GUID(Structure):
    _fields_ = [("Data1", c_uint32), ("Data2", c_uint16), ("Data3", c_uint16), ("Data4", c_ubyte * 8)]


class DOT11_SSID(Structure):
    _fields_ = [("uSSIDLength", ULONG), ("ucSSID", c_ubyte * 32)]


class WLAN_INTERFACE_INFO(Structure):
    _fields_ = [("InterfaceGuid", GUID), ("strInterfaceDescription", WCHAR256), ("isState", DWORD)]


class WLAN_INTERFACE_INFO_LIST(Structure):
    _fields_ = [("dwNumberOfItems", DWORD), ("dwIndex", DWORD), ("Items", WLAN_INTERFACE_INFO * 1)]


class WLAN_ASSOCIATION_ATTRIBUTES(Structure):
    _fields_ = [("dot11Ssid", DOT11_SSID), ("dot11BssType", DWORD), ("dot11Bssid", c_ubyte * 6),
                ("dot11PhyType", DWORD), ("uDot11PhyIndex", ULONG), ("wlanSignalQuality", ULONG),
                ("ulRxRate", ULONG), ("ulTxRate", ULONG)]


class WLAN_SECURITY_ATTRIBUTES(Structure):
    _fields_ = [("bSecurityEnabled", BOOL), ("bOneXEnabled", BOOL), ("dot11AuthAlgorithm", DWORD),
                ("dot11CipherAlgorithm", DWORD)]


class WLAN_CONNECTION_ATTRIBUTES(Structure):
    _fields_ = [("isState", DWORD), ("wlanConnectionMode", DWORD), ("strProfileName", WCHAR256),
                ("wlanAssociationAttributes", WLAN_ASSOCIATION_ATTRIBUTES),
                ("wlanSecurityAttributes", WLAN_SECURITY_ATTRIBUTES)]


class WLAN_AVAILABLE_NETWORK(Structure):
    _fields_ = [("strProfileName", WCHAR256), ("dot11Ssid", DOT11_SSID), ("dot11BssType", DWORD),
                ("uNumberOfBssids", ULONG), ("bNetworkConnectable", BOOL), ("wlanNotConnectableReason", DWORD),
                ("uNumberOfPhyTypes", ULONG), ("dot11PhyTypes", DWORD * 8), ("bMorePhyTypes", BOOL),
                ("wlanSignalQuality", ULONG), ("bSecurityEnabled", BOOL), ("dot11DefaultAuthAlgorithm", DWORD),
                ("dot11DefaultCipherAlgorithm", DWORD), ("dwFlags", DWORD), ("dwReserved", DWORD)]


class WLAN_AVAILABLE_NETWORK_LIST(Structure):
    _fields_ = [("dwNumberOfItems", DWORD), ("dwIndex", DWORD), ("Items", WLAN_AVAILABLE_NETWORK * 1)]


class WLAN_RATE_SET(Structure):
    _fields_ = [("uRateSetLength", ULONG), ("usRateSet", c_uint16 * 126)]


class WLAN_BSS_ENTRY(Structure):
    _fields_ = [("dot11Ssid", DOT11_SSID), ("uPhyId", ULONG), ("dot11Bssid", c_ubyte * 6),
                ("dot11BssType", DWORD), ("dot11BssPhyType", DWORD), ("lRssi", c_int32),
                ("uLinkQuality", ULONG), ("bInRegDomain", c_ubyte), ("usBeaconPeriod", c_uint16),
                ("ullTimestamp", c_uint64), ("ullHostTimestamp", c_uint64),
                ("usCapabilityInformation", c_uint16), ("ulChCenterFrequency", ULONG),
                ("wlanRateSet", WLAN_RATE_SET), ("ulIeOffset", ULONG), ("ulIeSize", ULONG)]


class WLAN_BSS_LIST(Structure):
    _fields_ = [("dwTotalSize", DWORD), ("dwNumberOfItems", DWORD), ("Items", WLAN_BSS_ENTRY * 1)]


class WLAN_PROFILE_INFO(Structure):
    _fields_ = [("strProfileName", WCHAR256), ("dwFlags", DWORD)]


class WLAN_PROFILE_INFO_LIST(Structure):
    _fields_ = [("dwNumberOfItems", DWORD), ("dwIndex", DWORD), ("Items", WLAN_PROFILE_INFO * 1)]


class WLAN_CONNECTION_PARAMETERS(Structure):
    _fields_ = [("wlanConnectionMode", DWORD), ("strProfile", c_wchar_p), ("pDot11Ssid", POINTER(DOT11_SSID)),
                ("pDesiredBssidList", c_void_p), ("dot11BssType", DWORD), ("dwFlags", DWORD)]


class NDIS_OBJECT_HEADER(Structure):
    _fields_ = [("Type", c_ubyte), ("Revision", c_ubyte), ("Size", c_uint16)]


class DOT11_BSSID_LIST(Structure):
    _fields_ = [("Header", NDIS_OBJECT_HEADER), ("uNumOfEntries", ULONG),
                ("uTotalNumOfEntries", ULONG), ("BSSIDs", (c_ubyte * 6) * 1)]


def wstr(units) -> str:
    return bytes(units).decode("utf-16-le", errors="replace").split("\0", 1)[0]


def ssid_text(ssid: DOT11_SSID) -> str:
    n = min(int(ssid.uSSIDLength), 32)
    return bytes(ssid.ucSSID[:n]).decode("utf-8", errors="replace")


def mac_text(mac) -> str:
    return ":".join(f"{b:02x}" for b in mac)


def auth_label(algorithm: int) -> str:
    return AUTH_ALGORITHMS.get(int(algorithm), "Unknown")


def channel_and_band(freq_khz: int) -> tuple[str, str]:
    try:
        mhz = int(freq_khz) // 1000
    except (TypeError, ValueError):
        return "", ""
    if mhz == 2484:
        return "14", "2.4 GHz"
    if 2400 <= mhz < 2500:
        return str((mhz - 2407) // 5), "2.4 GHz"
    if 5150 <= mhz < 5925:
        return str((mhz - 5000) // 5), "5 GHz"
    if 5925 <= mhz <= 7125:
        if mhz == 5935:
            return "2", "6 GHz"
        if mhz >= 5955:
            return str((mhz - 5950) // 5), "6 GHz"
        return "", "6 GHz"
    return "", ""


def parse_bssid(bssid: str) -> bytes:
    """Validate a MAC address (aa:bb:cc:dd:ee:ff or dashes) and return its 6 bytes."""
    normalized = bssid.replace("-", ":") if isinstance(bssid, str) else ""
    if not _MAC_RE.fullmatch(normalized):
        raise WlanError(f"invalid BSSID {bssid!r}")
    return bytes(int(part, 16) for part in normalized.split(":"))


def make_bssid_list(bssid: str) -> DOT11_BSSID_LIST:
    """Build a one-entry DOT11_BSSID_LIST for WlanConnect's pDesiredBssidList."""
    raw = parse_bssid(bssid)
    result = DOT11_BSSID_LIST()
    result.Header.Type = NDIS_OBJECT_TYPE_DEFAULT
    result.Header.Revision = DOT11_BSSID_LIST_REVISION_1
    result.Header.Size = sizeof(DOT11_BSSID_LIST)
    result.uNumOfEntries = 1
    result.uTotalNumOfEntries = 1
    for i, value in enumerate(raw):
        result.BSSIDs[0][i] = value
    return result


def make_connect_parameters(profile: str, bssid: str | None = None) -> tuple[WLAN_CONNECTION_PARAMETERS, list]:
    """Build WlanConnect parameters (and the objects they point to) for an optional target BSSID."""
    name = _safe_arg(profile)
    bss_type = BSS_TYPE_INFRASTRUCTURE if bssid is not None else BSS_TYPE_ANY
    params = WLAN_CONNECTION_PARAMETERS(CONNECTION_MODE_PROFILE, name, None, None, bss_type, 0)
    keepalive: list = [params, name]
    if bssid is not None:
        bssid_list = make_bssid_list(bssid)
        keepalive.append(bssid_list)
        params.pDesiredBssidList = ctypes.cast(ctypes.pointer(bssid_list), c_void_p)
    return params, keepalive


def rate_mbps(kbps: int) -> float | None:
    """Convert a WLAN association rate from kbps to Mbps; 0 means unknown."""
    value = int(kbps)
    return round(value / 1000.0, 1) if value > 0 else None


@dataclass(frozen=True)
class ApIeInfo:
    width_mhz: int | None = None
    vendor: str = ""
    model: str = ""
    features: tuple[str, ...] = ()
    channel_utilization: int | None = None
    station_count: int | None = None
    generation: str = ""
    auth: str = ""


def phy_label(phy_type: int) -> str:
    return PHY_LABELS.get(int(phy_type), "")


def iter_ies(blob: bytes):
    i, n = 0, len(blob)
    while i + 2 <= n:
        eid, length = blob[i], blob[i + 1]
        end = i + 2 + length
        if end > n:
            break
        yield eid, blob[i + 2:end]
        i = end


def _ht_width(payload: bytes) -> int:
    return 40 if len(payload) >= 2 and (payload[1] & 0x03) in (1, 3) else 20


def _vht_width(payload: bytes) -> int | None:
    if not payload:
        return None
    return {0: None, 1: 80, 2: 160, 3: 80}.get(payload[0] & 0x03)


def _he_6ghz_width(payload: bytes) -> int | None:
    if len(payload) < 12 or payload[0] != EXT_ID_HE_OPERATION:
        return None
    params = int.from_bytes(payload[1:4], "little")
    if not params & (1 << 17):
        return None
    offset = 7
    if params & (1 << 14):
        offset += 3
    if params & (1 << 15):
        offset += 1
    if len(payload) < offset + 5:
        return None
    return {0: 20, 1: 40, 2: 80, 3: 160}.get(payload[offset + 1] & 0x03)


def _eht_width(payload: bytes) -> int | None:
    if len(payload) < 3 or payload[0] != EXT_ID_EHT_OPERATION or not payload[1] & 0x01:
        return None
    return {0: 20, 1: 40, 2: 80, 3: 160, 4: 320}.get(payload[2] & 0x07)


def _clean_text(raw: bytes, limit: int = 64) -> str:
    text = raw.decode("utf-8", errors="replace")
    text = "".join(ch for ch in text if ch >= " " and ch != "\x7f").strip()
    return text[:limit]


def _wps_vendor_model(payload: bytes) -> tuple[str, str] | None:
    if len(payload) < 5 or payload[:3] != WPS_OUI or payload[3] != WPS_TYPE:
        return None
    attrs: dict[int, bytes] = {}
    i = 4
    while i + 4 <= len(payload):
        kind = int.from_bytes(payload[i:i + 2], "big")
        length = int.from_bytes(payload[i + 2:i + 4], "big")
        value = payload[i + 4:i + 4 + length]
        if len(value) < length:
            break
        attrs.setdefault(kind, value)
        i += 4 + length
    vendor = _clean_text(attrs.get(0x1021, b""))
    name = _clean_text(attrs.get(0x1023, b""))
    number = _clean_text(attrs.get(0x1024, b""))
    return vendor, name or number


def _suite_auth(suites: list[tuple[bytes, int]], *, wpa1: bool = False) -> str:
    kinds: set[str] = set()
    enterprise: set[int] = set()
    suite_oui = WPA_OUI if wpa1 else RSN_OUI
    for oui, kind in suites:
        if oui != suite_oui:
            continue
        if wpa1:
            if kind == 1:
                enterprise.add(kind)
            elif kind == 2:
                kinds.add("psk")
            continue
        if kind in AKM_SAE:
            kinds.add("sae")
        elif kind in AKM_PSK:
            kinds.add("psk")
        elif kind in AKM_OWE:
            kinds.add("owe")
        elif kind in AKM_ENTERPRISE:
            enterprise.add(kind)
    if wpa1:
        if "psk" in kinds:
            return "WPA-Personal"
        if enterprise:
            return "WPA-Enterprise"
        return ""
    if enterprise:
        if enterprise & AKM_ENTERPRISE_192:
            return "WPA3-Enterprise 192-bit"
        if enterprise & AKM_ENTERPRISE_WPA3:
            return "WPA3-Enterprise"
        return "WPA2-Enterprise"
    if "sae" in kinds and "psk" in kinds:
        return "WPA2/WPA3-Personal"
    if "sae" in kinds:
        return "WPA3-Personal"
    if "psk" in kinds:
        return "WPA2-Personal"
    if "owe" in kinds:
        return "OWE"
    return ""


def _rsn_auth(payload: bytes, *, wpa1: bool = False) -> str:
    """Parse RSN (or WPA vendor) AKM suites; the payload starts at the version field."""
    if len(payload) < 8 or int.from_bytes(payload[0:2], "little") != 1:
        return ""
    offset = 6  # version + group cipher suite
    pairwise_count = int.from_bytes(payload[offset:offset + 2], "little")
    offset += 2
    if pairwise_count > (len(payload) - offset) // 4:
        return ""
    offset += pairwise_count * 4
    if len(payload) < offset + 2:
        return ""
    akm_count = int.from_bytes(payload[offset:offset + 2], "little")
    offset += 2
    if akm_count > (len(payload) - offset) // 4:
        return ""
    suites = []
    for i in range(akm_count):
        start = offset + i * 4
        suites.append((payload[start:start + 3], payload[start + 3]))
    return _suite_auth(suites, wpa1=wpa1)


def _wpa_vendor_auth(payload: bytes) -> str:
    if len(payload) < 6 or payload[:4] != WPA_OUI + bytes([WPA_IE_TYPE]):
        return ""
    return _rsn_auth(payload[4:], wpa1=True)


def parse_ies(blob: bytes) -> ApIeInfo:
    width: int | None = None
    ht = vht = he = eht = False
    vendor = model = ""
    features: list[str] = []
    utilization: int | None = None
    stations: int | None = None
    has_rm = has_mdie = False
    bss_transition = False
    auth = ""
    saw_security = False
    for eid, payload in iter_ies(blob):
        if eid == EID_VENDOR_SPECIFIC:
            wps = _wps_vendor_model(payload)
            if wps is not None and not (vendor or model):
                vendor, model = wps
            if payload[:4] == WPA_OUI + bytes([WPA_IE_TYPE]):
                saw_security = True
                if not auth:
                    auth = _wpa_vendor_auth(payload)
        elif eid == EID_RSN:
            saw_security = True
            parsed_auth = _rsn_auth(payload)
            if parsed_auth:
                auth = parsed_auth
        elif eid == EID_EXTENSION and payload:
            ext = payload[0]
            if ext in (EXT_ID_HE_CAPABILITIES, EXT_ID_HE_OPERATION):
                he = True
            if ext in (EXT_ID_EHT_CAPABILITIES, EXT_ID_EHT_OPERATION):
                eht = True
            if ext == EXT_ID_HE_OPERATION:
                w = _he_6ghz_width(payload)
                if w is not None:
                    width = w
            elif ext == EXT_ID_EHT_OPERATION:
                w = _eht_width(payload)
                if w is not None:
                    width = w
        elif eid == EID_HT_OPERATION:
            ht = True
            width = _ht_width(payload)
        elif eid == EID_VHT_OPERATION:
            vht = True
            w = _vht_width(payload)
            width = w if w is not None else (width or 20)
        elif eid == EID_RM_ENABLED_CAPABILITIES:
            has_rm = True
        elif eid in (EID_MOBILITY_DOMAIN, EID_FAST_BSS_TRANSITION):
            has_mdie = True
        elif eid == EID_EXTENDED_CAPABILITIES and len(payload) >= 3:
            if payload[2] & 0x08:
                bss_transition = True
        elif eid == EID_BSS_LOAD and len(payload) >= 3:
            stations = int.from_bytes(payload[0:2], "little")
            utilization = min(100, round(payload[2] * 100 / 255))
    if has_rm:
        features.append("802.11k")
    if bss_transition:
        features.append("802.11v")
    if has_mdie:
        features.append("802.11r")
    generation = ("Wi-Fi 7 (802.11be)" if eht else "Wi-Fi 6 (802.11ax)" if he
                  else "Wi-Fi 5 (802.11ac)" if vht else "Wi-Fi 4 (802.11n)" if ht else "")
    if not auth and blob and not saw_security:
        auth = "Open"
    return ApIeInfo(width_mhz=width, vendor=vendor, model=model, features=tuple(features),
                    channel_utilization=utilization, station_count=stations, generation=generation,
                    auth=auth)


def _align_up(value: int, alignment: int) -> int:
    return ((value + alignment - 1) // alignment) * alignment


def read_bss_buffer(list_ptr) -> bytes:
    try:
        contents = list_ptr.contents
        total = int(contents.dwTotalSize)
        count = bounded_count(contents.dwNumberOfItems, MAX_BSS_ITEMS)
    except (AttributeError, ValueError, TypeError):
        return b""
    if total < WLAN_BSS_LIST.Items.offset or count <= 0:
        return b""
    size = min(total, MAX_BSS_BUFFER)
    try:
        raw = ctypes.string_at(ctypes.addressof(contents), size)
    except (OSError, ValueError):
        return b""
    count = min(count, max(0, (size - WLAN_BSS_LIST.Items.offset) // sizeof(WLAN_BSS_ENTRY)))
    header = size.to_bytes(4, "little") + count.to_bytes(4, "little")
    return header + raw[WLAN_BSS_LIST.Items.offset:]


def iter_bss_entries(raw: bytes):
    if len(raw) < WLAN_BSS_LIST.Items.offset:
        return
    total = int.from_bytes(raw[0:4], "little")
    count = bounded_count(int.from_bytes(raw[4:8], "little"), MAX_BSS_ITEMS)
    limit = min(len(raw), total if total >= WLAN_BSS_LIST.Items.offset else len(raw))
    entry_size = sizeof(WLAN_BSS_ENTRY)
    pos = WLAN_BSS_LIST.Items.offset
    for _ in range(max(0, count)):
        if pos + entry_size > limit:
            break
        entry = WLAN_BSS_ENTRY.from_buffer_copy(raw[pos:pos + entry_size])
        ie_offset, ie_size = int(entry.ulIeOffset), int(entry.ulIeSize)
        ie_start = pos + ie_offset
        ie_end = ie_start + ie_size
        ie_ok = (ie_offset >= entry_size and ie_size <= MAX_IE_BLOB
                 and ie_start <= limit and ie_end <= limit)
        if ie_ok:
            ie = raw[ie_start:ie_end] if ie_size else b""
            step_end = max(ie_end, pos + entry_size)
        else:
            ie = b""
            step_end = pos + entry_size
        yield entry, ie
        next_pos = _align_up(step_end, BSS_ENTRY_ALIGN)
        if next_pos <= pos:
            break
        pos = next_pos


def rate_set_max_mbps(rate_set) -> float | None:
    try:
        length = min(max(int(rate_set.uRateSetLength), 0), 126)
        rates = [int(v) & 0x7FFF for v in rate_set.usRateSet[:length]]
        rates = [v for v in rates if v > 0]
    except (AttributeError, TypeError, ValueError):
        return None
    return round(max(rates) * 0.5, 1) if rates else None


def to_connection(alias: str, attrs: WLAN_CONNECTION_ATTRIBUTES) -> CurrentConnection:
    assoc, sec = attrs.wlanAssociationAttributes, attrs.wlanSecurityAttributes
    return CurrentConnection(
        interface=alias, state=INTERFACE_STATES.get(int(attrs.isState), "unknown"),
        ssid=ssid_text(assoc.dot11Ssid), bssid=mac_text(assoc.dot11Bssid),
        auth=auth_label(sec.dot11AuthAlgorithm), signal=int(assoc.wlanSignalQuality),
        profile=wstr(attrs.strProfileName),
        rx_rate_mbps=rate_mbps(assoc.ulRxRate), tx_rate_mbps=rate_mbps(assoc.ulTxRate),
    )


def to_networks(available, bss_entries) -> list[VisibleNetwork]:
    """Merge the available-network list (security) with the BSS list (per-radio signal and channel)."""
    nets: dict[str, VisibleNetwork] = {}
    for a in available:
        ssid = ssid_text(a.dot11Ssid)
        if not ssid or int(a.dot11BssType) != BSS_TYPE_INFRASTRUCTURE:
            continue
        auth = auth_label(a.dot11DefaultAuthAlgorithm)
        existing = nets.get(ssid)
        if existing is None:
            nets[ssid] = VisibleNetwork(ssid=ssid, auth=auth)
        elif security_rank(auth) > security_rank(existing.auth):
            existing.auth = auth
    for item in bss_entries:
        if isinstance(item, tuple):
            b, ie_data = item
        else:
            b, ie_data = item, b""
        net = nets.get(ssid_text(b.dot11Ssid))
        if net is None:
            continue
        channel, band = channel_and_band(b.ulChCenterFrequency)
        rssi = int(b.lRssi)
        info = parse_ies(ie_data)
        phy = info.generation if info.generation.startswith("Wi-Fi 7") else (
            phy_label(b.dot11BssPhyType) or info.generation)
        if phy == "Wi-Fi 6 (802.11ax)" and band == "6 GHz":
            phy = "Wi-Fi 6E (802.11ax)"
        net.bsses.append(Bss(
            bssid=mac_text(b.dot11Bssid), signal=min(max(int(b.uLinkQuality), 0), 100),
            channel=channel, band=band, rssi_dbm=rssi if rssi != 0 else None,
            width_mhz=info.width_mhz, phy=phy, max_rate_mbps=rate_set_max_mbps(b.wlanRateSet),
            vendor=info.vendor, model=info.model, features=info.features,
            channel_utilization=info.channel_utilization, station_count=info.station_count,
            auth=info.auth,
        ))
        if info.auth and security_rank(info.auth) > security_rank(net.auth):
            net.auth = info.auth
    return list(nets.values())


def parse_profile_xml(name: str, xml_text: str) -> Profile:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise WlanError(f"Unreadable profile XML for {name!r}") from exc

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    ssid, mode, auths = name, "", []
    for el in root.iter():
        tag, text = local(el.tag), (el.text or "").strip()
        if tag == "SSID":
            for child in el:
                if local(child.tag) == "name" and child.text:
                    ssid = child.text.strip()
        elif tag == "connectionMode":
            mode = {"auto": "Connect automatically", "manual": "Connect manually"}.get(text, text)
        elif tag == "authentication":
            label = PROFILE_AUTH.get(text.lower(), text)
            if label not in auths:
                auths.append(label)
    return Profile(name=name, ssid=ssid, auth=tuple(auths), connection_mode=mode)


def bounded_count(value, limit: int = MAX_WLAN_ITEMS) -> int:
    try:
        count = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(count, max(0, int(limit))))


def _items(list_ptr, list_type, item_type, limit: int = MAX_WLAN_ITEMS):
    n = bounded_count(list_ptr.contents.dwNumberOfItems, limit)
    return (item_type * n).from_address(ctypes.addressof(list_ptr.contents) + list_type.Items.offset)


EXPECTED_SIZES = {WLAN_INTERFACE_INFO: 532, WLAN_CONNECTION_ATTRIBUTES: 604, WLAN_AVAILABLE_NETWORK: 628,
                  WLAN_BSS_ENTRY: 360, WLAN_PROFILE_INFO: 516, DOT11_BSSID_LIST: 20}


def validate_struct_layout() -> None:
    """Raise WlanError instead of crashing at import time (and keep working under python -O)."""
    mismatches = [f"{t.__name__} is {sizeof(t)}, expected {n}"
                  for t, n in EXPECTED_SIZES.items() if sizeof(t) != n]
    if mismatches:
        raise WlanError("WLAN structure layout mismatch: " + "; ".join(mismatches))


class NativeWlanClient(WlanClient):
    backend = "wlanapi"
    supports_bssid = True

    def __init__(self, ip_check=has_usable_address, sleep=time.sleep, online_check=None,
                 monotonic=time.monotonic):
        super().__init__(runner=self._no_netsh, ip_check=ip_check, sleep=sleep,
                         online_check=online_check, monotonic=monotonic)
        if sys.platform != "win32":
            raise WlanError("wlanapi is only available on Windows")
        validate_struct_layout()
        self._api = ctypes.WinDLL("wlanapi.dll")
        self._ip = ctypes.WinDLL("iphlpapi.dll")
        self._lock = threading.RLock()
        self._declare()
        negotiated, handle = DWORD(), c_void_p()
        self._check("WlanOpenHandle", self._api.WlanOpenHandle(2, None, byref(negotiated), byref(handle)))
        self._handle = handle
        self._guids: dict[str, GUID] = {}

    @staticmethod
    def _no_netsh(_args):
        raise WlanError("netsh is not used by the native backend")

    def _declare(self) -> None:
        a, P = self._api, POINTER
        a.WlanOpenHandle.argtypes = [DWORD, c_void_p, P(DWORD), P(c_void_p)]
        a.WlanCloseHandle.argtypes = [c_void_p, c_void_p]
        a.WlanFreeMemory.argtypes = [c_void_p]
        a.WlanFreeMemory.restype = None
        a.WlanEnumInterfaces.argtypes = [c_void_p, c_void_p, P(P(WLAN_INTERFACE_INFO_LIST))]
        a.WlanQueryInterface.argtypes = [c_void_p, P(GUID), DWORD, c_void_p, P(DWORD), P(c_void_p), c_void_p]
        a.WlanGetAvailableNetworkList.argtypes = [c_void_p, P(GUID), DWORD, c_void_p,
                                                  P(P(WLAN_AVAILABLE_NETWORK_LIST))]
        a.WlanGetNetworkBssList.argtypes = [c_void_p, P(GUID), P(DOT11_SSID), DWORD, BOOL, c_void_p,
                                            P(P(WLAN_BSS_LIST))]
        a.WlanGetProfileList.argtypes = [c_void_p, P(GUID), c_void_p, P(P(WLAN_PROFILE_INFO_LIST))]
        a.WlanGetProfile.argtypes = [c_void_p, P(GUID), c_wchar_p, c_void_p, P(c_void_p), P(DWORD), P(DWORD)]
        a.WlanConnect.argtypes = [c_void_p, P(GUID), P(WLAN_CONNECTION_PARAMETERS), c_void_p]
        for fn in ("WlanOpenHandle", "WlanCloseHandle", "WlanEnumInterfaces", "WlanQueryInterface",
                   "WlanGetAvailableNetworkList", "WlanGetNetworkBssList", "WlanGetProfileList",
                   "WlanGetProfile", "WlanConnect"):
            getattr(a, fn).restype = DWORD
        self._ip.ConvertInterfaceGuidToLuid.argtypes = [P(GUID), P(c_uint64)]
        self._ip.ConvertInterfaceLuidToAlias.argtypes = [P(c_uint64), c_wchar_p, c_size_t]

    @staticmethod
    def _check(fn: str, code: int) -> None:
        if code != 0:
            raise WlanError(f"{fn} failed with Windows error {code}")

    def close(self) -> None:
        with self._lock:
            if self._handle:
                self._api.WlanCloseHandle(self._handle, None)
                self._handle = None

    def recover(self) -> None:
        """Close a possibly-stale handle, reopen the WLAN service and forget cached adapter GUIDs."""
        with self._lock:
            if self._handle:
                try:
                    self._api.WlanCloseHandle(self._handle, None)
                except Exception:
                    log.debug("closing stale WLAN handle failed", exc_info=True)
                self._handle = None
            self._guids = {}
            negotiated, handle = DWORD(), c_void_p()
            self._check("WlanOpenHandle", self._api.WlanOpenHandle(2, None, byref(negotiated), byref(handle)))
            self._handle = handle

    def _alias(self, guid: GUID, fallback: str) -> str:
        luid, buf = c_uint64(), ctypes.create_unicode_buffer(257)
        if self._ip.ConvertInterfaceGuidToLuid(byref(guid), byref(luid)) == 0 and \
                self._ip.ConvertInterfaceLuidToAlias(byref(luid), buf, 257) == 0 and buf.value:
            return buf.value
        return fallback

    def _enum(self) -> list[tuple[str, GUID, int]]:
        with self._lock:
            lst = POINTER(WLAN_INTERFACE_INFO_LIST)()
            self._check("WlanEnumInterfaces", self._api.WlanEnumInterfaces(self._handle, None, byref(lst)))
            try:
                found = []
                for info in _items(lst, WLAN_INTERFACE_INFO_LIST, WLAN_INTERFACE_INFO, limit=64):
                    guid = GUID.from_buffer_copy(info.InterfaceGuid)
                    alias = self._alias(guid, wstr(info.strInterfaceDescription))
                    found.append((alias, guid, int(info.isState)))
                self._guids = {alias: guid for alias, guid, _ in found}
                return found
            finally:
                self._api.WlanFreeMemory(lst)

    def _guid(self, interface: str | None) -> tuple[str, GUID]:
        # Always re-enumerate: a cached GUID can be stale after a driver reset or adapter change.
        items = self._enum()
        if interface:
            items = [i for i in items if i[0] == interface]
        if not items:
            raise WlanError(f"Wi-Fi adapter {interface or ''} not found".replace("  ", " "))
        return items[0][0], items[0][1]

    def interfaces(self) -> list[CurrentConnection]:
        result = []
        for alias, guid, state in self._enum():
            with self._lock:
                size, data = DWORD(), c_void_p()
                code = self._api.WlanQueryInterface(self._handle, byref(guid), OPCODE_CURRENT_CONNECTION,
                                                    None, byref(size), byref(data), None)
                if code == ERROR_INVALID_STATE:
                    result.append(CurrentConnection(interface=alias, state=INTERFACE_STATES.get(state, "unknown")))
                    continue
                self._check("WlanQueryInterface", code)
                try:
                    attrs = WLAN_CONNECTION_ATTRIBUTES.from_address(data.value)
                    result.append(to_connection(alias, attrs))
                finally:
                    self._api.WlanFreeMemory(data)
        return result

    def profile_names(self, interface: str | None = None) -> list[str]:
        _, guid = self._guid(interface)
        with self._lock:
            lst = POINTER(WLAN_PROFILE_INFO_LIST)()
            self._check("WlanGetProfileList", self._api.WlanGetProfileList(self._handle, byref(guid), None, byref(lst)))
            try:
                return [wstr(p.strProfileName) for p in _items(lst, WLAN_PROFILE_INFO_LIST, WLAN_PROFILE_INFO)]
            finally:
                self._api.WlanFreeMemory(lst)

    def profile(self, name: str, interface: str | None = None) -> Profile:
        _, guid = self._guid(interface)
        with self._lock:
            xml_ptr, flags, access = c_void_p(), DWORD(0), DWORD()
            self._check("WlanGetProfile", self._api.WlanGetProfile(
                self._handle, byref(guid), _safe_arg(name), None, byref(xml_ptr), byref(flags), byref(access)))
            try:
                text = ctypes.wstring_at(xml_ptr.value)
            finally:
                self._api.WlanFreeMemory(xml_ptr)
        return parse_profile_xml(name, text)

    def visible_networks(self, interface: str | None = None) -> list[VisibleNetwork]:
        _, guid = self._guid(interface)
        with self._lock:
            avail = POINTER(WLAN_AVAILABLE_NETWORK_LIST)()
            self._check("WlanGetAvailableNetworkList",
                        self._api.WlanGetAvailableNetworkList(self._handle, byref(guid), 0, None, byref(avail)))
            try:
                bss = POINTER(WLAN_BSS_LIST)()
                try:
                    self._check("WlanGetNetworkBssList", self._api.WlanGetNetworkBssList(
                        self._handle, byref(guid), None, BSS_TYPE_INFRASTRUCTURE, 0, None, byref(bss)))
                    raw_bss = read_bss_buffer(bss)
                finally:
                    if bss:
                        self._api.WlanFreeMemory(bss)
                return to_networks(_items(avail, WLAN_AVAILABLE_NETWORK_LIST, WLAN_AVAILABLE_NETWORK),
                                   iter_bss_entries(raw_bss))
            finally:
                self._api.WlanFreeMemory(avail)

    def _request_connect(self, profile: str, interface: str, bssid: str | None = None) -> None:
        _, guid = self._guid(interface)
        params, _keepalive = make_connect_parameters(profile, bssid)
        with self._lock:
            self._check("WlanConnect", self._api.WlanConnect(self._handle, byref(guid), byref(params), None))


def create_client() -> WlanClient:
    """Native API on Windows; netsh if wlanapi cannot be opened (e.g. the WLAN service is off)."""
    if sys.platform == "win32":
        try:
            return NativeWlanClient()
        except (OSError, WlanError, AttributeError):
            log.warning("wlanapi unavailable, falling back to netsh", exc_info=True)
    return WlanClient()
