from wifipicker.cli import format_aps, main
from wifipicker.wlan import Bss, CurrentConnection, Profile, VisibleNetwork


class FakeWlan:
    backend = "fake"

    def __init__(self, cur, profiles, visible):
        self._cur, self._profiles, self._visible = cur, profiles, visible

    def current(self, interface=None):
        return self._cur

    def profiles(self, interface=None):
        return self._profiles

    def visible_networks(self, interface=None):
        return self._visible


def _fake():
    cur = CurrentConnection("Wi-Fi", "connected", "Home", "aa:bb:cc:dd:ee:01", "WPA2-Personal",
                            50, "Home", 866.7, 780.0)
    home = VisibleNetwork("Home", "WPA2-Personal", "CCMP", [
        Bss("aa:bb:cc:dd:ee:01", 50, "36", "5 GHz", -55),
        Bss("aa:bb:cc:dd:ee:02", 85, "149", "5 GHz", -45),
    ])
    neighbor = VisibleNetwork("Neighbor", "WPA2-Personal", "CCMP", [
        Bss("ff:ee:dd:cc:bb:aa", 70, "36", "5 GHz", -60),
    ])
    profiles = [Profile("Home", "Home", ("WPA2-Personal",)),
                Profile("Office", "Office", ("WPA2-Personal",))]
    return FakeWlan(cur, profiles, [neighbor, home])


def test_format_aps_reports_current_ap_rates_and_per_bssid_detail():
    lines = format_aps(_fake())
    assert lines[0] == "Current: Home on Wi-Fi (signal 50%)"
    assert lines[1] == ("  AP aa:bb:cc:dd:ee:01 · 5 GHz · ch 36 · -55 dBm · "
                        "link rx 866.7 Mbps, tx 780 Mbps")
    assert "  Home [saved: Home] WPA2-Personal" in lines
    assert "      aa:bb:cc:dd:ee:02 · signal 85% · 5 GHz · ch 149 · congestion 1 · -45 dBm" in lines
    assert "    * aa:bb:cc:dd:ee:01 · signal 50% · 5 GHz · ch 36 · congestion 2 · -55 dBm" in lines
    assert "  Neighbor [not saved] WPA2-Personal" in lines
    assert "      ff:ee:dd:cc:bb:aa · signal 70% · 5 GHz · ch 36 · congestion 2 · -60 dBm" in lines
    assert lines[-1] == "  Saved but not visible: Office"


def test_format_aps_when_not_connected_or_rates_unavailable():
    cur = CurrentConnection("Wi-Fi", "connected", "Home", "aa:bb:cc:dd:ee:01", "WPA2-Personal",
                            50, "Home")
    visible = [VisibleNetwork("Home", "WPA2-Personal", "CCMP", [Bss("aa:bb:cc:dd:ee:01", 50, "36", "5 GHz")])]
    lines = format_aps(FakeWlan(cur, [], visible))
    assert "link rates unavailable" in lines[1] and "dBm" not in lines[1]

    dots = CurrentConnection("Wi-Fi", "disconnected")
    hidden = VisibleNetwork("", "Open", "None", [Bss("de:ad:be:ef:00:02", 40, "6", "2.4 GHz", -80)])
    lines = format_aps(FakeWlan(dots, [], [hidden]))
    assert lines[0] == "Current: not connected"
    assert "  <hidden> [not saved] Open" in lines
    assert "      de:ad:be:ef:00:02 · signal 40% · 2.4 GHz · ch 6 · congestion 1 · -80 dBm" in lines


def test_main_aps_command_dispatches_and_prints(monkeypatch, capsys):
    monkeypatch.setattr("wifipicker.wlan_native.create_client", lambda: _fake())
    assert main(["aps"]) == 0
    out, err = capsys.readouterr()
    assert "Current: Home on Wi-Fi (signal 50%)" in out
    assert "aa:bb:cc:dd:ee:02" in out
    assert "(Wi-Fi backend: fake)" in err
