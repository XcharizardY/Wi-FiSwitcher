from wifipicker.config import Config
from wifipicker.steering import SteerTarget, channel_congestion, steer_target
from wifipicker.wlan import Bss, CurrentConnection, VisibleNetwork


def _current(ssid="Home", bssid="aa", signal=50):
    return CurrentConnection("Wi-Fi", "connected", ssid, bssid, "WPA2-Personal", signal, ssid)


def _net(ssid, *bsses):
    return VisibleNetwork(ssid, "WPA2-Personal", "CCMP", list(bsses))


def test_requires_same_ssid_another_bssid_and_signal_gap():
    visible = [
        _net("Home", Bss("aa", 99), Bss("bb", 79), Bss("cc", 80)),
        _net("Other", Bss("dd", 100)),
    ]
    target = steer_target(_current(signal=60), visible, Config())
    assert target == SteerTarget("cc", 80, "", "", 0)
    assert steer_target(_current(signal=60), visible, Config(steer_signal_gap=21)) is None
    assert steer_target(_current(signal=61), visible, Config()) is None  # 80 - 61 = 19 < 20
    # Gap is relative to the current signal: at signal 50, bb (79) qualifies too.
    assert steer_target(_current(signal=50), visible, Config()).bssid == "cc"


def test_smaller_gap_unknown_signals_and_disabled_steering_do_not_steer():
    visible = [_net("Home", Bss("bb", 85))]
    assert steer_target(_current(signal=70), visible, Config()) is None
    assert steer_target(_current(signal=None), visible, Config()) is None
    assert steer_target(_current(bssid=""), visible, Config()) is None
    assert steer_target(_current(signal=50), visible, Config(steer_same_ssid=False)) is None
    assert steer_target(_current(signal=50), [_net("Home", Bss("bb", None), Bss("cc", 90))],
                        Config()).bssid == "cc"
    assert steer_target(_current(signal=50), [_net("Home", Bss("bb", None))], Config()) is None
    assert steer_target(_current(signal=50), [], Config()) is None


def test_prefers_5_and_6_ghz_over_2_4_ghz():
    visible = [
        _net("Home",
             Bss("aa", 40, "6", "2.4 GHz"),
             Bss("two", 95, "6", "2.4 GHz"),
             Bss("five", 65, "36", "5 GHz"),
             Bss("six", 62, "37", "6 GHz")),
    ]
    target = steer_target(_current(signal=40), visible, Config())
    assert target.bssid == "five" and target.band == "5 GHz"
    # Among comparable 5/6 GHz bands with equal congestion, the stronger signal wins.
    visible[0].bsses[2].signal = 61
    assert steer_target(_current(signal=40), visible, Config()).bssid == "six"


def test_less_congested_channel_wins_before_signal():
    visible = [
        _net("Home",
             Bss("aa", 30, "165", "5 GHz"),
             Bss("crowded", 90, "36", "5 GHz"),
             Bss("quiet", 70, "149", "5 GHz")),
        _net("Neighbor", Bss("n1", 50, "36", "5 GHz"), Bss("n2", 50, "36", "5 GHz")),
    ]
    assert channel_congestion(visible) == {
        ("5 GHz", "165"): 1, ("5 GHz", "36"): 3, ("5 GHz", "149"): 1,
    }
    target = steer_target(_current(signal=30), visible, Config())
    assert target.bssid == "quiet" and target.congestion == 1 and target.channel == "149"
    assert target == SteerTarget("quiet", 70, "5 GHz", "149", 1)


def test_channel_congestion_is_counted_per_band():
    visible = [_net("A",
                    Bss("1", 50, "6", "2.4 GHz"),
                    Bss("2", 50, "6", "6 GHz"),
                    Bss("3", 50, "6", "2.4 GHz"),
                    Bss("4", 50, "", ""))]
    assert channel_congestion(visible) == {("2.4 GHz", "6"): 2, ("6 GHz", "6"): 1}


def test_known_channel_and_bssid_order_break_ties_deterministically():
    visible = [_net("Home",
                    Bss("BB", 90, "149", "5 GHz"),
                    Bss("aa", 90, "149", "5 GHz"),
                    Bss("unknown", 99, "", "5 GHz"))]
    target = steer_target(_current(bssid="cur", signal=40), visible, Config())
    assert target.bssid == "aa"
    assert (target.band, target.channel, target.congestion, target.signal) == ("5 GHz", "149", 2, 90)


def test_excluded_targets_are_skipped_case_insensitively():
    visible = [_net("Home", Bss("aa", 40), Bss("BB", 90), Bss("cc", 70))]
    assert steer_target(_current(signal=40), visible, Config()).bssid == "bb"
    assert steer_target(_current(signal=40), visible, Config(), exclude=["BB"]).bssid == "cc"
    assert steer_target(_current(signal=40), visible, Config(), exclude=["bb", "CC"]) is None


def test_measured_quality_skips_failed_and_worse_than_current_aps():
    visible = [_net("Home", Bss("aa", 50), Bss("bb", 95), Bss("cc", 90), Bss("dd", 75))]
    quality = {"aa": 60.0, "bb": 0.0, "cc": 20.0, "dd": 70.0}
    target = steer_target(_current(signal=50), visible, Config(), bss_quality=quality)
    assert target.bssid == "dd"
    assert target.quality == 70.0
    assert target.evidence == "measured quality 70 vs 60"

    quality = {"aa": 60.0, "bb": 95.0, "cc": 80.0, "dd": 70.0}
    target = steer_target(_current(signal=50), visible, Config(), bss_quality=quality,
                          failed=["BB"])
    assert target.bssid == "cc" and target.quality == 80.0

    quality = {"aa": 70.0, "bb": 60.0, "cc": 80.0, "dd": 65.0}
    target = steer_target(_current(signal=50), visible, Config(), bss_quality=quality)
    assert target.bssid == "cc" and target.quality == 80.0


def test_measured_quality_beats_stronger_unmeasured_signal():
    visible = [_net("Home", Bss("aa", 40), Bss("bb", 95), Bss("cc", 70))]
    target = steer_target(_current(signal=40), visible, Config(),
                          bss_quality={"cc": 85.0})
    assert target.bssid == "cc"
    assert target.evidence == "measured quality 85"

    visible = [_net("Home", Bss("aa", 40), Bss("bb", 95), Bss("cc", 70))]
    target = steer_target(_current(signal=40), visible, Config(), bss_quality={"cc": 12.0})
    assert target.bssid == "cc" and target.quality == 12.0


def test_advertised_utilization_and_station_count_break_ties():
    visible = [_net("Home",
                    Bss("aa", 30, "36", "5 GHz"),
                    Bss("bb", 95, "36", "5 GHz", channel_utilization=85, station_count=2),
                    Bss("cc", 80, "36", "5 GHz", channel_utilization=15, station_count=40),
                    Bss("dd", 75, "36", "5 GHz", channel_utilization=15, station_count=5))]
    quality = {"aa": 40.0, "bb": 50.0, "cc": 50.0, "dd": 50.0}
    target = steer_target(_current(signal=30), visible, Config(), bss_quality=quality)
    assert target.bssid == "dd"
    assert target.utilization == 15 and target.station_count == 5
    assert target.evidence == ("measured quality 50 vs 40; advertised utilization 15%; "
                               "stations 5")

    visible[0].bsses.pop()
    target = steer_target(_current(signal=30), visible, Config(), bss_quality=quality)
    assert target.bssid == "cc" and target.utilization == 15 and target.station_count == 40

    bb = Bss("bb", 95, "36", "5 GHz", channel_utilization=90)
    cc = Bss("cc", 70, "36", "5 GHz", channel_utilization=10)
    target = steer_target(_current(signal=30), [_net("Home", Bss("aa", 30, "36", "5 GHz"), bb, cc)],
                          Config())
    assert target.bssid == "cc" and target.evidence == "advertised utilization 10%"


def test_steering_skips_weaker_security_access_points():
    visible = [_net("Home",
                    Bss("aa", 50, auth="WPA2-Personal"),
                    Bss("rogue", 99, auth="Open"),
                    Bss("strong", 80, auth="WPA2-Personal"))]
    assert steer_target(_current(signal=40), visible, Config()).bssid == "strong"

    cur = CurrentConnection("Wi-Fi", "connected", "Home", "aa", "WPA3-Personal", 50, "Home")
    visible = [_net("Home",
                    Bss("aa", 50, auth="WPA3-Personal"),
                    Bss("weak", 99, auth="WPA2-Personal"),
                    Bss("ok", 70, auth="WPA2/WPA3-Personal"))]
    assert steer_target(cur, visible, Config()).bssid == "ok"
    visible[0].bsses = [Bss("aa", 50, auth="WPA3-Personal"),
                        Bss("weak", 99, auth="WPA2-Personal")]
    assert steer_target(cur, visible, Config()) is None


def test_steering_uses_visible_network_auth_when_current_auth_missing():
    cur = CurrentConnection("Wi-Fi", "connected", "Home", "aa", "", 50, "Home")
    visible = [_net("Home",
                    Bss("aa", 50, auth="WPA2-Personal"),
                    Bss("rogue", 99, auth="Open"),
                    Bss("strong", 75, auth="WPA2-Personal"))]
    assert steer_target(cur, visible, Config()).bssid == "strong"
