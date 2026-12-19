"""Windows Native Wifi API (wlanapi.dll) backend.

Returns structured data, so it works the same on every Windows display language.
Strings are declared as UTF-16 code-unit arrays (not c_wchar) so structure sizes
match Windows on any platform and the conversion functions can be unit-tested.
Profile XML is read without WLAN_PROFILE_GET_PLAINTEXT_KEY, so passwords are never read.
"""
from __future__ import annotations

import ctypes
import logging
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
from ctypes import (POINTER, Structure, byref, c_int32, c_size_t, c_ubyte, c_uint16, c_uint32,
                    c_uint64, c_void_p, c_wchar_p, sizeof)

from .wlan import (Bss, CurrentConnection, Profile, VisibleNetwork, WlanClient, WlanError, _safe_arg,
                   has_ipv4)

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


# pure conversions (unit-tested) -------------------------------------------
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
    mhz = int(freq_khz) // 1000
    if mhz == 2484:
        return "14", "2.4 GHz"
    if 2400 <= mhz < 2500:
        return str((mhz - 2407) // 5), "2.4 GHz"
    if 5150 <= mhz < 5925:
        return str((mhz - 5000) // 5), "5 GHz"
    if 5925 <= mhz <= 7125:
        return str((mhz - 5950) // 5), "6 GHz"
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
        if not ssid or int(a.dot11BssType) != BSS_TYPE_INFRASTRUCTURE or ssid in nets:
            continue
        nets[ssid] = VisibleNetwork(ssid=ssid, auth=auth_label(a.dot11DefaultAuthAlgorithm))
    for b in bss_entries:
        net = nets.get(ssid_text(b.dot11Ssid))
        if net is None:
            continue
        channel, band = channel_and_band(b.ulChCenterFrequency)
        rssi = int(b.lRssi)
        net.bsses.append(Bss(bssid=mac_text(b.dot11Bssid), signal=int(b.uLinkQuality), channel=channel,
                             band=band, rssi_dbm=rssi if rssi != 0 else None))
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


def _items(list_ptr, list_type, item_type):
    n = int(list_ptr.contents.dwNumberOfItems)
    return (item_type * n).from_address(ctypes.addressof(list_ptr.contents) + list_type.Items.offset)


# client ------------------------------------------------------------------
class NativeWlanClient(WlanClient):
    backend = "wlanapi"
    supports_bssid = True

    def __init__(self, ip_check=has_ipv4, sleep=time.sleep):
        super().__init__(runner=self._no_netsh, ip_check=ip_check, sleep=sleep)
        if sys.platform != "win32":
            raise WlanError("wlanapi is only available on Windows")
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
                for info in _items(lst, WLAN_INTERFACE_INFO_LIST, WLAN_INTERFACE_INFO):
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
            bss = POINTER(WLAN_BSS_LIST)()
            try:
                self._check("WlanGetNetworkBssList", self._api.WlanGetNetworkBssList(
                    self._handle, byref(guid), None, BSS_TYPE_INFRASTRUCTURE, 0, None, byref(bss)))
                try:
                    return to_networks(_items(avail, WLAN_AVAILABLE_NETWORK_LIST, WLAN_AVAILABLE_NETWORK),
                                       _items(bss, WLAN_BSS_LIST, WLAN_BSS_ENTRY))
                finally:
                    self._api.WlanFreeMemory(bss)
            finally:
                self._api.WlanFreeMemory(avail)

    def _request_connect(self, profile: str, interface: str, bssid: str | None = None) -> None:
        _, guid = self._guid(interface)
        params, keepalive = make_connect_parameters(profile, bssid)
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


EXPECTED_SIZES = {WLAN_INTERFACE_INFO: 532, WLAN_CONNECTION_ATTRIBUTES: 604, WLAN_AVAILABLE_NETWORK: 628,
                  WLAN_BSS_ENTRY: 360, WLAN_PROFILE_INFO: 516, DOT11_BSSID_LIST: 20}
assert all(sizeof(t) == n for t, n in EXPECTED_SIZES.items()), "WLAN structure layout mismatch"
