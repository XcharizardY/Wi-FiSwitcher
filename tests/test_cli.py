from types import SimpleNamespace

from wifipicker import cli as cli_module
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


def test_format_aps_shows_metadata_with_explicit_labels_and_legend():
    cur = CurrentConnection("Wi-Fi", "connected", "Home", "aa:bb:cc:dd:ee:01", "WPA2-Personal",
                            80, "Home", 5764.8, 4321.0)
    b1 = Bss("aa:bb:cc:dd:ee:01", 80, "37", "6 GHz", -48, width_mhz=320, phy="Wi-Fi 7",
             max_rate_mbps=5764.8, vendor="Acme", model="X1", features=("802.11k", "802.11r"),
             channel_utilization=35, station_count=4)
    b2 = Bss("aa:bb:cc:dd:ee:02", 55, "37", "6 GHz", -70)
    wlan = FakeWlan(cur, [Profile("Home", "Home", ("WPA2-Personal",))],
                    [VisibleNetwork("Home", "WPA2-Personal", "CCMP", [b1, b2])])
    lines = format_aps(wlan)
    assert lines[0] == "Current: Home on Wi-Fi (signal 80%)"
    current = lines[1]
    for expected in ("AP aa:bb:cc:dd:ee:01", "6 GHz", "ch 37", "-48 dBm",
                     "link rx 5764.8 Mbps, tx 4321 Mbps", "width 320 MHz", "Wi-Fi 7",
                     "5764.8 Mbps max theoretical rate", "Acme X1",
                     "features 802.11k/802.11r", "advertised channel utilization 35%",
                     "stations 4"):
        assert expected in current, expected
    assert "congestion" not in current
    assert lines[2] == ""
    legend = lines[3]
    assert legend.startswith("Access points (* = connected; congestion = visible BSSIDs")
    assert "advertised channel utilization is reported by the AP, not measured" in legend
    assert "max theoretical rate is the PHY rate set, not a measured speed" in legend
    star_line = next(line for line in lines if "aa:bb:cc:dd:ee:01" in line and line.startswith("    *"))
    assert "congestion 2" in star_line
    assert "advertised channel utilization 35%" in star_line and "stations 4" in star_line
    other_line = next(line for line in lines if "aa:bb:cc:dd:ee:02" in line)
    assert "congestion 2" in other_line
    assert "advertised channel utilization" not in other_line
    assert "stations" not in other_line


class GapWlan:
    backend = "fake"

    def __init__(self, start="Home"):
        self.profile = start
        self.connect_calls = []

    def current(self, interface=None):
        return CurrentConnection("Wi-Fi", "connected", self.profile, "aa", "WPA2-Personal",
                                 60, self.profile)

    def profiles(self, interface=None):
        return [Profile("Home", "Home", ("WPA2-Personal",), "auto"),
                Profile("Office", "Office", ("WPA2-Personal",), "auto")]


def test_switch_gap_restores_origin_by_default(monkeypatch, capsys):
    wlan = GapWlan()

    def fake_measure(wlan_arg, iface, target):
        assert wlan_arg is wlan and iface == "Wi-Fi"
        wlan.connect_calls.append(target)
        wlan.profile = target
        return (1.0 if target == "Office" else 0.5), True

    monkeypatch.setattr(cli_module, "_measure", fake_measure)
    args = SimpleNamespace(profile="Office", no_restore=False)
    assert cli_module.cmd_switch_gap(wlan, args) == 0
    assert wlan.connect_calls == ["Office", "Home"]
    assert wlan.profile == "Home"
    out = capsys.readouterr().out
    assert "Home -> Office: connected, longest gap 1.0s" in out
    assert "Office -> Home: connected, longest gap 0.5s (restore)" in out
    assert "Profile order unchanged." in out
    assert "Worst gap 1.0s -> fast: idle-only tests are enough" in out


def test_switch_gap_no_restore_stays_on_tested_profile(monkeypatch, capsys):
    wlan = GapWlan()

    def fake_measure(wlan_arg, iface, target):
        wlan.connect_calls.append(target)
        wlan.profile = target
        return 2.0, True

    monkeypatch.setattr(cli_module, "_measure", fake_measure)
    args = SimpleNamespace(profile="Office", no_restore=True)
    assert cli_module.cmd_switch_gap(wlan, args) == 0
    assert wlan.connect_calls == ["Office"]
    assert wlan.profile == "Office"
    out = capsys.readouterr().out
    assert "(restore)" not in out
    assert "Worst gap 2.0s -> fast" in out


def test_switch_gap_skips_restore_when_test_left_origin_connected(monkeypatch, capsys):
    wlan = GapWlan()
    calls = []

    def fake_measure(wlan_arg, iface, target):
        calls.append(target)
        return 0.0, False

    monkeypatch.setattr(cli_module, "_measure", fake_measure)
    args = SimpleNamespace(profile="Office", no_restore=False)
    assert cli_module.cmd_switch_gap(wlan, args) == 0
    assert calls == ["Office"] and wlan.profile == "Home"
    out = capsys.readouterr().out
    assert "Home -> Office: FAILED, longest gap 0.0s" in out
    assert "(restore)" not in out
    assert "Worst gap 0.0s -> fast" in out


def test_longest_gap_is_unavailable_without_any_successful_probe():
    assert cli_module.longest_gap([]) is None
    assert cli_module.longest_gap([(1.0, False), (2.0, False)]) is None
    assert cli_module.longest_gap([(1.0, True), (2.0, False), (4.0, True)]) == 3.0
    assert cli_module.longest_gap([(1.0, True), (2.5, False)]) == 1.5


def test_switch_gap_reports_unavailable_measurements_without_judging(monkeypatch, capsys):
    wlan = GapWlan()
    monkeypatch.setattr(cli_module, "_measure", lambda wlan_arg, iface, target: (None, True))
    args = SimpleNamespace(profile="Office", no_restore=False)
    assert cli_module.cmd_switch_gap(wlan, args) == 0
    out = capsys.readouterr().out
    assert ("Home -> Office: connected, longest gap unavailable "
            "(no successful connectivity probes)") in out
    assert "cannot judge switch gap" in out
    assert "Worst gap" not in out


def test_switch_gap_requires_connected_wifi(capsys):
    class Disconnected:
        def current(self, interface=None):
            return CurrentConnection("Wi-Fi", "disconnected")

    assert cli_module.cmd_switch_gap(
        Disconnected(), SimpleNamespace(profile="Office", no_restore=False)) == 1
    assert "Not connected to Wi-Fi." in capsys.readouterr().out


def test_switch_gap_cli_flags_no_restore_and_legacy_back(monkeypatch, capsys):
    wlan = GapWlan()
    calls = []

    def fake_measure(wlan_arg, iface, target):
        calls.append(target)
        wlan.profile = target
        return 1.5, True

    monkeypatch.setattr(cli_module, "_measure", fake_measure)
    monkeypatch.setattr("wifipicker.wlan_native.create_client", lambda: wlan)
    assert main(["switch-gap", "Office", "--no-restore"]) == 0
    assert calls == ["Office"] and wlan.profile == "Office"
    assert "(restore)" not in capsys.readouterr().out

    wlan2 = GapWlan()
    calls2 = []

    def fake_measure2(wlan_arg, iface, target):
        calls2.append(target)
        wlan_arg.profile = target
        return 1.5, True

    monkeypatch.setattr(cli_module, "_measure", fake_measure2)
    monkeypatch.setattr("wifipicker.wlan_native.create_client", lambda: wlan2)
    assert main(["switch-gap", "Office", "--back"]) == 0
    assert calls2 == ["Office", "Home"] and wlan2.profile == "Home"
    assert "(restore)" in capsys.readouterr().out
