import ctypes

from wifipicker.wlan_events import (GUID, WLAN_NOTIFICATION_DATA, WLAN_NOTIFICATION_SOURCE_ACM,
                                    WLAN_NOTIFICATION_SOURCE_MSM, WLAN_NOTIFICATION_SOURCE_NONE,
                                    WlanNotifier, interesting_notification)

# WLAN_NOTIFICATION_ACM values (wlanapi.h, after L2_NOTIFICATION_CODE_PUBLIC_BEGIN = 0)
ACM_CONNECTION_COMPLETE = 10
ACM_CONNECTION_ATTEMPT_FAIL = 11
ACM_INTERFACE_ARRIVAL = 13
ACM_INTERFACE_REMOVAL = 14
ACM_DISCONNECTED = 21
ACM_OPERATIONAL_STATE_CHANGE = 27
ACM_SCAN_COMPLETE = 7
ACM_SCAN_LIST_REFRESH = 26
# WLAN_NOTIFICATION_MSM values (wlanapi.h)
MSM_CONNECTED = 4
MSM_ROAMING_END = 6
MSM_DISCONNECTED = 10
MSM_LINK_DEGRADED = 15
MSM_LINK_IMPROVED = 16
MSM_SIGNAL_QUALITY_CHANGE = 8
SOURCE_SECURITY = 0x0020


def test_acm_connection_lifecycle_events_are_interesting():
    for code in (ACM_CONNECTION_COMPLETE, ACM_CONNECTION_ATTEMPT_FAIL, ACM_DISCONNECTED,
                 ACM_INTERFACE_ARRIVAL, ACM_INTERFACE_REMOVAL, ACM_OPERATIONAL_STATE_CHANGE):
        assert interesting_notification(WLAN_NOTIFICATION_SOURCE_ACM, code), code


def test_msm_connection_roam_and_link_events_are_interesting():
    for code in (MSM_CONNECTED, MSM_ROAMING_END, MSM_DISCONNECTED, MSM_LINK_DEGRADED, MSM_LINK_IMPROVED):
        assert interesting_notification(WLAN_NOTIFICATION_SOURCE_MSM, code), code


def test_scans_signal_chatter_and_other_sources_are_ignored():
    assert not interesting_notification(WLAN_NOTIFICATION_SOURCE_ACM, ACM_SCAN_COMPLETE)
    assert not interesting_notification(WLAN_NOTIFICATION_SOURCE_ACM, ACM_SCAN_LIST_REFRESH)
    assert not interesting_notification(WLAN_NOTIFICATION_SOURCE_MSM, MSM_SIGNAL_QUALITY_CHANGE)
    assert not interesting_notification(SOURCE_SECURITY, MSM_CONNECTED)
    assert not interesting_notification(WLAN_NOTIFICATION_SOURCE_NONE, ACM_CONNECTION_COMPLETE)


def _data(source: int, code: int):
    return ctypes.pointer(WLAN_NOTIFICATION_DATA(source, code, GUID(), 0, None))


def test_notifier_forwards_only_interesting_events_to_callback():
    fired = []
    notifier = object.__new__(WlanNotifier)  # skip opening a real WLAN handle
    notifier._callback = lambda: fired.append(1)
    notifier._on_notification(None, None)
    notifier._on_notification(ctypes.POINTER(WLAN_NOTIFICATION_DATA)(), None)
    assert fired == []
    notifier._on_notification(_data(WLAN_NOTIFICATION_SOURCE_ACM, ACM_SCAN_COMPLETE), None)
    assert fired == []
    notifier._on_notification(_data(WLAN_NOTIFICATION_SOURCE_MSM, MSM_ROAMING_END), None)
    notifier._on_notification(_data(WLAN_NOTIFICATION_SOURCE_ACM, ACM_DISCONNECTED), None)
    assert len(fired) == 2
