from wifipicker.config import Config
from wifipicker.decision import (Candidate, DecisionEngine, evil_twin_warnings, ineligible_reason,
                                 switch_and_verify, visible_signal)
from wifipicker.history import History
from wifipicker.probe import ProbeResult
from wifipicker.wlan import Bss, CurrentConnection, Profile, VisibleNetwork


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def prof(name, auth="WPA2-Personal"):
    return Profile(name, name, (auth,))


def net(ssid, auth="WPA2-Personal", signal=80):
    return VisibleNetwork(ssid, auth, "CCMP", [Bss("00:00:00:00:00:01", signal)])


def cand(name, score):
    return Candidate(prof(name), net(name), score)


def engine(**kw):
    clock = Clock()
    return DecisionEngine(Config(**kw), clock), clock


def make_bad(e, n=3):
    for _ in range(n):
        e.record_quality(10)


def test_needs_bad_streak():
    e, _ = engine()
    make_bad(e, 2)
    assert not e.evaluate("Home", 20, [cand("Office", 90)]).switch
    e.record_quality(80)
    make_bad(e, 2)
    assert e.bad_streak == 2


def test_switches_when_clearly_better():
    e, _ = engine()
    make_bad(e)
    d = e.evaluate("Home", 40, [cand("Office", 70), cand("Cafe", 55)])
    assert d.switch and d.target.profile.name == "Office"


def test_ties_and_small_wins_do_not_switch():
    e, _ = engine()
    make_bad(e)
    assert not e.evaluate("Home", 60, [cand("Office", 60)]).switch
    assert not e.evaluate("Home", 60, [cand("Office", 75)]).switch  # 25% < 30%
    assert e.evaluate("Home", 60, [cand("Office", 78)]).switch


def test_cooldown_prevents_flapping():
    e, clock = engine(cooldown_s=900)
    make_bad(e)
    e.note_switch()
    make_bad(e)
    assert not e.evaluate("Home", 10, [cand("Office", 90)]).switch
    clock.t += 901
    assert e.evaluate("Home", 10, [cand("Office", 90)]).switch


def test_failed_and_untested_candidates_ignored():
    e, _ = engine()
    make_bad(e)
    assert not e.evaluate("Home", 0, [cand("Office", 0), cand("New", None)]).switch
    assert not e.evaluate("Home", 0, [cand("Office", 45)]).switch  # below min_good_score


def test_eligibility_rules():
    cfg = Config(deny_list=["Bad"])
    assert ineligible_reason(prof("Bad"), [net("Bad")], cfg) == "on deny list"
    assert ineligible_reason(prof("Open", "Open"), [net("Open", "Open")], cfg)
    assert ineligible_reason(prof("Home"), [net("Home", "Open")], cfg)  # evil twin
    assert ineligible_reason(prof("Home"), [net("Home", signal=10)], cfg) == "weak signal"
    assert ineligible_reason(prof("Home"), [], cfg) == "not visible"
    assert ineligible_reason(prof("Home"), [net("Home", "WPA3-Personal")], cfg) is None
    assert ineligible_reason(prof("Home"), [net("Home")], Config(allow_list=["Office"])) == "not on allow list"


def test_evil_twin_warning():
    warnings = evil_twin_warnings([prof("Home")], [net("Home"), net("Home", "Open")])
    assert len(warnings) == 1 and "fake copy" in warnings[0]


class FakeWlan:
    def __init__(self, current="Home", fail=()):
        self.on, self.fail, self.calls = current, set(fail), []

    def connect(self, profile, interface, timeout=20.0):
        self.calls.append(profile)
        if profile in self.fail:
            return False
        self.on = profile
        return True

    def current(self, interface=None):
        return CurrentConnection("Wi-Fi", "connected", self.on, "aa", "WPA2-Personal", 80, self.on)


def test_forced_bad_switch_rolls_back():
    e, _ = engine()
    wlan, history = FakeWlan(), History(":memory:")
    bad = lambda speed_test=False: ProbeResult(0, True, 290, 50, 0.4, 1, False)  # noqa: E731
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 50, bad, history, e)
    assert out.rolled_back and not out.switched and wlan.calls == ["Office", "Home"] and wlan.on == "Home"
    assert len(history.recent("Office")) == 1


def test_connect_failure_rolls_back_and_records_failure():
    e, _ = engine()
    wlan, history = FakeWlan(fail={"Office"}), History(":memory:")
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 50, None, history, e)
    assert out.rolled_back and wlan.on == "Home"
    assert not history.recent("Office")[0].ok


def test_good_switch_stays():
    e, _ = engine()
    wlan = FakeWlan()
    good = lambda speed_test=False: ProbeResult(0, True, 20, 1, 0, 100, False)  # noqa: E731
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 30, good, History(":memory:"), e)
    assert out.switched and wlan.on == "Office"


def test_required_score_is_capped():
    e, _ = engine()
    assert e.required_score(90) == 100
    make_bad(e)
    assert not e.evaluate("Home", 90, [cand("Office", 99.5)]).switch
    assert e.evaluate("Home", 90, [cand("Office", 100)]).switch


def test_failed_candidate_is_skipped_during_backoff():
    e, clock = engine(cooldown_s=900)
    make_bad(e)
    e.note_failed("Office")
    d = e.evaluate("Home", 10, [cand("Office", 90), cand("Cafe", 70)])
    assert d.switch and d.target.profile.name == "Cafe"
    d = e.evaluate("Home", 10, [cand("Office", 90)])
    assert not d.switch and "recently failed" in d.reason
    clock.t += 901
    d = e.evaluate("Home", 10, [cand("Office", 90)])
    assert d.switch and d.target.profile.name == "Office"


def test_rollback_does_not_start_cooldown_and_benches_target():
    e, _ = engine(cooldown_s=900)
    make_bad(e)
    wlan, history = FakeWlan(), History(":memory:")
    bad = lambda speed_test=False: ProbeResult(0, True, 290, 50, 0.4, 1, False)  # noqa: E731
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 50, bad, history, e)
    assert out.rolled_back and not out.switched and "back on Home" in out.reason
    assert e.last_switch is None and e.bad_streak == 3
    d = e.evaluate("Home", 10, [cand("Office", 90), cand("Cafe", 70)])
    assert d.switch and d.target.profile.name == "Cafe"


def test_failed_rollback_is_reported():
    e, _ = engine()
    make_bad(e)
    wlan, history = FakeWlan(fail={"Office", "Home"}), History(":memory:")
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 50, None, history, e)
    assert out.rolled_back and "could not return to Home" in out.reason
    assert e.last_switch is None and e.bad_streak == 3


def test_emergency_ignores_streak_cooldown_and_min_score():
    e, clock = engine(cooldown_s=900, min_good_score=80)
    # no bad streak yet, and well below min_good_score, but any working network beats a dead one
    d = e.evaluate("Home", 0, [cand("Office", 20), cand("Cafe", 10)], emergency=True)
    assert d.switch and d.target.profile.name == "Office"
    # during cooldown
    e.note_switch()
    assert not e.evaluate("Home", 0, [cand("Office", 90)]).switch
    d = e.evaluate("Home", 0, [cand("Office", 90)], emergency=True)
    assert d.switch and d.target.profile.name == "Office"
    clock.t += 1
    make_bad(e, 1)
    d = e.evaluate("Home", 10, [cand("Office", 1)], emergency=True)
    assert d.switch and d.target.profile.name == "Office"


def test_emergency_ignores_unusable_and_benched_candidates():
    e, clock = engine(cooldown_s=900, min_good_score=80)
    assert not e.evaluate("Home", 0, [cand("Office", 0), cand("New", None)], emergency=True).switch
    assert not e.evaluate("Home", 0, [cand("Office", 0)], emergency=True).switch
    e.note_failed("Office")
    d = e.evaluate("Home", 0, [cand("Office", 90), cand("Cafe", 10)], emergency=True)
    assert d.switch and d.target.profile.name == "Cafe"
    d = e.evaluate("Home", 0, [cand("Office", 90)], emergency=True)
    assert not d.switch and "recently failed" in d.reason
    clock.t += 901
    d = e.evaluate("Home", 0, [cand("Office", 90)], emergency=True)
    assert d.switch and d.target.profile.name == "Office"


def test_switch_and_verify_rolls_back_failed_target_even_when_old_score_zero():
    e, _ = engine(cooldown_s=900)
    wlan, history = FakeWlan(), History(":memory:")
    failed = lambda speed_test=False: ProbeResult.failed("no endpoint reachable")  # noqa: E731
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 0, failed, history, e)
    assert out.rolled_back and not out.switched
    assert wlan.calls == ["Office", "Home"] and wlan.on == "Home"
    assert "Office failed its test" in out.reason and "back on Home" in out.reason
    assert not history.last("Office").ok and e.last_switch is None
    d = e.evaluate("Home", 0, [cand("Office", 90), cand("Cafe", 70)], emergency=True)
    assert d.switch and d.target.profile.name == "Cafe"


def test_switch_and_verify_uses_injected_connect():
    e, _ = engine()
    wlan, history, calls = FakeWlan(), History(":memory:"), []

    def connect(profile, interface):
        calls.append(profile)
        return wlan.connect(profile, interface)

    good = lambda speed_test=False: ProbeResult(0, True, 20, 1, 0, 100, False)  # noqa: E731
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 30, good, history, e, connect=connect)
    assert out.switched and calls == ["Office"] and wlan.on == "Office"


def test_switch_and_verify_reports_actual_final_profile_after_rollback():
    e, _ = engine()
    good = lambda speed_test=False: ProbeResult(0, True, 20, 1, 0, 100, False)  # noqa: E731
    bad = lambda speed_test=False: ProbeResult(0, True, 290, 50, 0.4, 1, False)  # noqa: E731
    wlan = FakeWlan()
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 30, good, History(":memory:"), e)
    assert out.switched and not out.rolled_back and out.final_profile == "Office"

    wlan = FakeWlan()
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 50, bad, History(":memory:"), e)
    assert out.rolled_back and not out.switched and out.final_profile == "Home"

    # Rollback attempted but failed: the adapter is still on the target network.
    wlan = FakeWlan(fail={"Home"})
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 50, bad, History(":memory:"), e)
    assert out.rolled_back and not out.switched and wlan.on == "Office"
    assert out.final_profile == "Office" and "could not return to Home" in out.reason

    class DisconnectedAfterFailure(FakeWlan):
        def connect(self, profile, interface, timeout=20.0):
            self.calls.append(profile)
            return False

        def current(self, interface=None):
            return CurrentConnection("Wi-Fi", "disconnected")

    wlan = DisconnectedAfterFailure()
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 50, None, History(":memory:"), e)
    assert out.rolled_back and not out.switched and out.final_profile == ""
    assert wlan.calls == ["Office", "Home"]


def test_switch_and_verify_probes_bound_interface_and_records_signal():
    e, _ = engine()
    wlan, history, calls = FakeWlan(), History(":memory:"), []

    def bound_probe(interface=None, speed_test=False):
        calls.append((interface, speed_test))
        return ProbeResult(0, True, 20, 1, 0, 100, False)

    out = switch_and_verify(wlan, "Wi-Fi 2", "Home", "Office", 30, bound_probe, history, e)
    assert out.switched and out.final_profile == "Office"
    assert calls == [("Wi-Fi 2", True)]
    rows = history.recent_results()
    assert rows[0]["network"] == "Office" and rows[0]["signal"] == 80


def test_switch_and_verify_shutdown_during_connect_skips_failure_and_rollback():
    e, _ = engine()
    make_bad(e)

    class StopConnect(FakeWlan):
        def __init__(self):
            super().__init__()
            self.stopped = False

        def connect(self, profile, interface, timeout=20.0):
            self.calls.append(profile)
            if profile == "Office":
                self.stopped = True
                return False
            self.on = profile
            return True

    wlan, history = StopConnect(), History(":memory:")
    out = switch_and_verify(
        wlan, "Wi-Fi", "Home", "Office", 50, None, history, e,
        stop_check=lambda: wlan.stopped)
    assert out.interrupted and not out.switched and not out.rolled_back
    assert wlan.calls == ["Office"] and wlan.on == "Home"
    assert history.recent("Office") == []
    assert e._failed_until == {} and e.last_switch is None and e.bad_streak == 3


def test_switch_and_verify_shutdown_during_verification_skips_history_and_bench():
    e, _ = engine()
    wlan, history = FakeWlan(), History(":memory:")
    stopped = False
    good = lambda speed_test=False: ProbeResult(0, True, 20, 1, 0, 100, False)  # noqa: E731

    def probe(interface=None, speed_test=False):
        nonlocal stopped
        stopped = True
        return good(speed_test=speed_test)

    out = switch_and_verify(
        wlan, "Wi-Fi", "Home", "Office", 30, probe, history, e,
        stop_check=lambda: stopped)
    assert out.interrupted and not out.switched and out.final_profile == "Office"
    assert wlan.on == "Office" and wlan.calls == ["Office"]
    assert history.recent_results() == []
    assert e._failed_until == {} and e.last_switch is None and e.bad_streak == 0


def test_switch_and_verify_shutdown_during_rollback_marks_interrupted():
    e, _ = engine()

    class RollbackStop(FakeWlan):
        def __init__(self):
            super().__init__()
            self.stopped = False

        def connect(self, profile, interface, timeout=20.0):
            self.calls.append(profile)
            if profile == "Office":
                self.on = "Office"
                return True
            self.stopped = True
            return False

    wlan, history = RollbackStop(), History(":memory:")
    failed = lambda speed_test=False: ProbeResult.failed("no endpoint reachable")  # noqa: E731
    out = switch_and_verify(
        wlan, "Wi-Fi", "Home", "Office", 50, failed, history, e,
        stop_check=lambda: wlan.stopped)
    assert out.interrupted and out.rolled_back and not out.switched
    assert out.final_profile == "Office" and wlan.calls == ["Office", "Home"]
    assert len(history.recent("Office")) == 1 and not history.recent("Office")[0].ok
    assert e._failed_until == {} and e.last_switch is None


def test_per_bss_weaker_security_is_excluded_from_signal_and_eligibility():
    profile = prof("Home", "WPA3-Personal")
    network = VisibleNetwork("Home", "WPA3-Personal", "CCMP", [
        Bss("aa", 95, auth="WPA2-Personal"),
        Bss("bb", 60, auth="WPA3-Personal"),
    ])
    assert visible_signal(profile, network) == 60
    assert ineligible_reason(profile, [network], Config()) is None

    only_weak = VisibleNetwork("Home", "WPA3-Personal", "CCMP", [
        Bss("aa", 95, auth="WPA2-Personal"),
    ])
    assert ineligible_reason(profile, [only_weak], Config()) == \
        "visible security type differs from saved profile"
    assert visible_signal(profile, only_weak) is None

    mixed_weak_safe = VisibleNetwork("Home", "WPA3-Personal", "CCMP", [
        Bss("aa", 99, auth="WPA2-Personal"),
        Bss("bb", 5, auth="WPA3-Personal"),
    ])
    assert ineligible_reason(profile, [mixed_weak_safe], Config(min_signal=20)) == "weak signal"


def test_ineligible_reason_rejects_weaker_same_class_network():
    profile = prof("Home", "WPA3-Personal")
    assert ineligible_reason(profile, [net("Home", "WPA2-Personal")], Config())


def test_evil_twin_warning_flags_weaker_same_ssid_ap():
    profile = prof("Home", "WPA3-Personal")
    network = VisibleNetwork("Home", "WPA3-Personal", "CCMP", [
        Bss("aa:bb:cc:dd:ee:01", 90, auth="WPA3-Personal"),
        Bss("aa:bb:cc:dd:ee:02", 95, auth="WPA2-Personal"),
    ])
    warnings = evil_twin_warnings([profile], [network])
    assert len(warnings) == 1
    assert "aa:bb:cc:dd:ee:02" in warnings[0]
    assert "WPA2-Personal" in warnings[0] and "fake copy" in warnings[0]


class BssidWlan(FakeWlan):
    def __init__(self, current="Home", fail=()):
        super().__init__(current, fail)
        self.bssid_calls = []

    def connect(self, profile, interface, timeout=20.0, bssid=None):
        if bssid is not None:
            self.bssid_calls.append((profile, bssid))
        return super().connect(profile, interface, timeout)


def test_switch_and_verify_targets_safe_bssid_only_for_target():
    e, _ = engine()
    wlan, history = BssidWlan(), History(":memory:")
    good = lambda speed_test=False: ProbeResult(0, True, 20, 1, 0, 100, False)  # noqa: E731
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 30, good, history, e,
                            connect=wlan.connect, target_bssid="bb:bb:bb:bb:bb:01")
    assert out.switched and wlan.on == "Office"
    assert wlan.bssid_calls == [("Office", "bb:bb:bb:bb:bb:01")]


def test_switch_and_verify_rolls_back_without_target_bssid():
    e, _ = engine()
    wlan, history = BssidWlan(), History(":memory:")
    bad = lambda speed_test=False: ProbeResult(0, True, 290, 50, 0.4, 1, False)  # noqa: E731
    out = switch_and_verify(wlan, "Wi-Fi", "Home", "Office", 50, bad, history, e,
                            connect=wlan.connect, target_bssid="bb:bb:bb:bb:bb:01")
    assert out.rolled_back and wlan.on == "Home"
    assert wlan.bssid_calls == [("Office", "bb:bb:bb:bb:bb:01")]
    assert wlan.calls == ["Office", "Home"]
