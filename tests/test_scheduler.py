from wifipicker.config import Config
from wifipicker.decision import DecisionEngine
from wifipicker.history import History
from wifipicker.probe import ProbeResult
from wifipicker.scheduler import Scheduler
from wifipicker.wlan import Bss, CurrentConnection, Profile, VisibleNetwork, WlanError

GOOD = (20, 1, 0.0, 100)
BAD = (290, 50, 0.4, 1)


class World:
    """Fake Windows: saved profiles, visible networks, and per-network quality."""

    def __init__(self, quality, on="Home"):
        self.quality, self.on, self.calls, self.t = quality, on, [], 1_000_000.0
        self.idle = False
        self.block = None
        self.fail: set[str] = set()
        self.fail_probe: set[str] = set()
        self.captive_probe: set[str] = set()
        self.timeouts: list[float] = []
        self.speed_flags: list[bool] = []

    def clock(self):
        return self.t

    # wlan
    def current(self, interface=None):
        return CurrentConnection("Wi-Fi", "connected", self.on, "aa", "WPA2-Personal", 80, self.on)

    def profiles(self, interface=None):
        return [Profile(n, n, ("WPA2-Personal",)) for n in self.quality]

    def visible_networks(self, interface=None):
        return [VisibleNetwork(n, "WPA2-Personal", "CCMP", [Bss("bb", 80)]) for n in self.quality]

    def connect(self, profile, interface, timeout=20.0):
        self.calls.append(profile)
        self.timeouts.append(timeout)
        if profile in self.fail:
            return False
        self.on = profile
        return True

    def probe(self, speed_test=False):
        self.speed_flags.append(bool(speed_test))
        if self.on in self.fail_probe:
            return ProbeResult.failed("no endpoint reachable", self.t)
        if self.on in self.captive_probe:
            return ProbeResult(self.t, False, None, None, 1.0, None, True, "captive portal")
        lat, jit, loss, spd = self.quality[self.on]
        return ProbeResult(self.t, True, lat, jit, loss, spd, False)

    # idle
    def set_interface(self, name):
        pass

    def sample(self):
        pass

    def busy_reason(self):
        if self.block:
            return self.block
        return None if self.idle else "recent keyboard or mouse input"

    def is_idle(self):
        return self.busy_reason() is None

    def switch_block_reason(self):
        return self.block


def make(world, conditions=None, **cfg):
    config = Config(**cfg)
    statuses = []
    s = Scheduler(config, world, History(":memory:"), DecisionEngine(config, world.clock), world,
                  probe_fn=world.probe, on_status=statuses.append, clock=world.clock, conditions=conditions)
    return s, statuses


class FakeConditions:
    """Stand-in for SystemConditions (no PowerShell / battery access in tests)."""

    def __init__(self, reason=None):
        self.reason = reason
        self.keys: list[str] = []
        self.invalidations = 0

    def pause_reason(self, now, key):
        self.keys.append(key)
        return self.reason

    def invalidate(self):
        self.invalidations += 1


def test_idle_sweep_tests_stale_network_and_moves_to_better_one():
    w = World({"Home": (150, 20, 0.05, 20), "Office": GOOD})
    s, statuses = make(w)
    s.tick()
    assert w.calls == []  # busy: no testing
    w.idle, w.t = True, w.t + 60
    s.tick()
    assert w.calls == ["Office"] and w.on == "Office"
    assert "moved to Office" in statuses[-1]["note"]


def test_idle_sweep_returns_home_when_nothing_better():
    w = World({"Home": GOOD, "Office": BAD})
    w.idle = True
    s, statuses = make(w)
    s.tick()
    assert w.calls == ["Office", "Home"] and w.on == "Home"


def test_bad_network_switches_after_streak_and_respects_block():
    w = World({"Home": GOOD, "Office": GOOD})
    w.idle = True
    s, _ = make(w, cooldown_s=0)
    s.tick()  # sweep gives Office history, returns Home (not 30% better)
    assert w.on == "Home"
    w.quality["Home"] = BAD
    w.block = "call in progress"
    for _ in range(3):
        w.t += 45
        s.tick()
    assert w.on == "Home"  # held during call
    w.block = None
    w.t += 45
    s.tick()
    assert w.on == "Office"


def test_switch_emits_event_and_undo_returns():
    w = World({"Home": (150, 20, 0.05, 20), "Office": GOOD})
    w.idle = True
    events = []
    s, statuses = make(w)
    s._on_switch = events.append
    s.tick()
    assert w.on == "Office" and events[-1]["from"] == "Home" and events[-1]["to"] == "Office"
    assert s.undo_available()
    assert s.undo() is True and w.on == "Home"
    assert "Undone" in statuses[-1]["note"] and not s.undo_available()


def test_undo_expires_and_skips_if_moved():
    w = World({"Home": (150, 20, 0.05, 20), "Office": GOOD})
    w.idle = True
    s, _ = make(w, undo_window_s=60)
    s.tick()
    w.t += 61
    assert not s.undo_available() and s.undo() is False and w.on == "Office"
    s.last_switch = {"from": "Home", "to": "Office", "ts": w.t}
    w.on = "Cafe"
    assert s.undo() is False and w.on == "Cafe"


def test_paused_only_checks():
    w = World({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, statuses = make(w)
    for _ in range(4):
        s.tick(allow_actions=False)
    assert w.calls == [] and statuses[-1]["state"] == "paused"


class InterruptWorld(World):
    """Simulates a call or user activity starting right after the first sweep test connects."""

    def __init__(self, quality, on="Home"):
        super().__init__(quality, on)
        self.interrupt_on: str | None = None
        self.trip_block: str | None = None
        self._tripped = False

    def connect(self, profile, interface, timeout=20.0):
        ok = super().connect(profile, interface, timeout)
        if ok and profile == self.interrupt_on:
            self._tripped = True
        return ok

    def probe(self, speed_test=False):
        result = super().probe(speed_test=speed_test)
        if self._tripped:
            self._tripped, self.idle, self.block = False, False, self.trip_block
        return result


def test_failed_connect_tries_next_candidate_without_cooldown():
    w = World({"Home": BAD, "Office": GOOD, "Cafe": (30, 2, 0.0, 50)})
    cfg = Config(cooldown_s=900)
    h = History(":memory:")
    h.add("Office", "aa", ProbeResult(w.t - 10, True, *GOOD, False))
    h.add("Cafe", "bb", ProbeResult(w.t - 10, True, 30, 2, 0.0, 50, False))
    s = Scheduler(cfg, w, h, DecisionEngine(cfg, w.clock), w, probe_fn=w.probe, clock=w.clock)
    w.fail = {"Office"}
    w.idle = True
    for _ in range(3):
        w.t += 45
        s.tick()
    assert w.on == "Home" and s.engine.last_switch is None
    w.t += 45
    s.tick()
    assert w.on == "Cafe" and s.engine.last_switch is not None


def test_failed_network_is_retested_on_next_sweep_not_after_hours():
    w = World({"Home": GOOD, "Office": GOOD})
    s, _ = make(w)
    s.history.add("Office", "", ProbeResult.failed("connect failed", w.t))
    assert not s._is_stale("Office")
    w.t += 1799
    assert not s._is_stale("Office")
    w.t += 1
    assert s._is_stale("Office")
    s.history.add("Cafe", "", ProbeResult(w.t, True, *GOOD, False))
    w.t += 1800
    assert not s._is_stale("Cafe")
    w.t += 21600
    assert s._is_stale("Cafe")


def test_fresh_bad_probes_switch_despite_good_history():
    w = World({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, _ = make(w, cooldown_s=0)
    for i in range(20):
        s.history.add("Home", "aa", ProbeResult(w.t - 86400 + i * 60, True, *GOOD, False))
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += 45
        s.tick()
    assert w.on == "Office"


def test_interrupted_sweep_returns_origin_instead_of_moving_to_best():
    w = InterruptWorld({"Home": (150, 20, 0.05, 20), "Office": GOOD, "Cafe": GOOD})
    w.idle = True
    w.interrupt_on = "Office"
    s, statuses = make(w)
    s.tick()
    assert w.on == "Home"
    assert "interrupted" in statuses[-1]["note"]
    assert w.calls == ["Office", "Home"]


def test_call_during_sweep_defers_return_until_clear():
    w = InterruptWorld({"Home": (150, 20, 0.05, 20), "Office": GOOD, "Cafe": GOOD})
    w.idle = True
    w.interrupt_on = "Office"
    w.trip_block = "call in progress"
    s, statuses = make(w)
    s.tick()
    assert w.on == "Office"
    assert "will return to Home" in statuses[-1]["note"]
    assert s._pending_return == {"from": "Office", "to": "Home"}
    w.block = None
    w.idle = True
    w.t += 45
    s.tick()
    assert w.on == "Home"
    assert s._pending_return is None


def test_pending_return_is_dropped_after_manual_network_change():
    w = World({"Home": (150, 20, 0.05, 20), "Office": GOOD, "Cafe": GOOD})
    s, _ = make(w)
    s._pending_return = {"from": "Office", "to": "Home"}
    w.on = "Cafe"
    s.tick()
    assert s._pending_return is None and w.on == "Cafe"


class FlakyWorld(World):
    def __init__(self, quality, on="Home"):
        super().__init__(quality, on)
        self.fail_on_current = 1
        self.recovered = 0

    def current(self, interface=None):
        if self.fail_on_current:
            self.fail_on_current -= 1
            raise WlanError("WLAN service unavailable")
        return super().current(interface)

    def recover(self):
        self.recovered += 1


class FakeWake:
    """Replaces the scheduler wake event so run() can be driven without real waiting."""

    def __init__(self, scheduler, stop_after):
        self.scheduler, self.stop_after, self.delays = scheduler, stop_after, []

    def clear(self):
        pass

    def set(self):
        pass

    def wait(self, timeout):
        self.delays.append(timeout)
        if len(self.delays) >= self.stop_after:
            self.scheduler._stopping.set()
        return True


def test_wlan_error_recovers_and_retries_soon():
    w = FlakyWorld({"Home": GOOD})
    s, statuses = make(w)
    wake = FakeWake(s, stop_after=2)
    s._wake = wake
    s.run()
    assert w.recovered == 1
    assert wake.delays == [s.RECOVER_RETRY_S, s.cfg.probe_interval_s]
    assert statuses[0]["state"] == "error"
    assert statuses[-1]["state"] == "good"


def test_quit_cleanup_restores_origin_even_when_blocked():
    w = World({"Home": GOOD, "Office": GOOD})
    s, _ = make(w)
    w.on = "Office"
    w.block = "call in progress"
    s._pending_return = {"from": "Office", "to": "Home"}
    s._cleanup_on_exit()
    assert w.on == "Home" and w.calls == ["Home"]
    assert w.timeouts == [s.CLEANUP_TIMEOUT_S]
    assert s._pending_return is None


def test_quit_cleanup_skips_after_manual_network_change():
    w = World({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    w.on = "Cafe"
    s, _ = make(w)
    s._pending_return = {"from": "Office", "to": "Home"}
    s._cleanup_on_exit()
    assert w.on == "Cafe" and w.calls == []
    assert s._pending_return is None


def test_quit_cleanup_noop_without_pending_return():
    w = World({"Home": GOOD})
    s, _ = make(w)
    s._cleanup_on_exit()
    assert w.calls == [] and w.on == "Home"


def test_scheduler_run_restores_pending_return_on_exit():
    w = World({"Home": GOOD, "Office": GOOD})
    w.on = "Office"
    s, _ = make(w)
    s._pending_return = {"from": "Office", "to": "Home"}
    s.stop()  # loop exits immediately; the finally block must still restore the origin
    s.run()
    assert w.on == "Home" and w.calls == ["Home"]


def test_fast_cadence_while_degraded_idle_then_normal_after_switch():
    w = World({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, statuses = make(w)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on == "Home" and s._next_delay == s.FAST_PROBE_INTERVAL_S
    assert "1/3" in statuses[-1]["note"]
    w.t += s._next_delay
    s.tick()
    assert s._next_delay == s.FAST_PROBE_INTERVAL_S
    w.t += s._next_delay
    s.tick()
    assert w.on == "Office" and s._next_delay == s.cfg.probe_interval_s


def test_degraded_switch_waits_until_idle_with_busy_note():
    w = World({"Home": BAD, "Office": GOOD})
    s, statuses = make(w)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += 45
        s.tick()
    assert w.on == "Home" and s._next_delay == s.cfg.probe_interval_s
    assert statuses[-1]["note"] == "Better network found, switch held: recent keyboard or mouse input"
    assert s.engine.bad_streak == 3
    w.idle = True
    w.t += s.cfg.probe_interval_s
    s.tick()
    assert w.on == "Office"


def test_emergency_switches_immediately_while_active():
    w = World({"Home": GOOD, "Office": GOOD})
    w.fail_probe = {"Home"}
    w.idle = False
    s, statuses = make(w)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    w.t += 1
    s.tick()
    assert w.on == "Office"
    assert "Switched to Office" in statuses[-1]["note"]
    assert s.engine.last_switch is not None
    assert s._next_delay == s.cfg.probe_interval_s


def test_captive_portal_is_emergency_and_switches_while_active():
    w = World({"Home": GOOD, "Office": GOOD})
    w.captive_probe = {"Home"}
    w.idle = False
    s, statuses = make(w)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on == "Office" and statuses[-1]["captive"] is True
    assert "Switched to Office" in statuses[-1]["note"]


def test_emergency_blocked_by_call_uses_fast_cadence_then_switches():
    w = World({"Home": GOOD, "Office": GOOD})
    w.fail_probe = {"Home"}
    w.block = "call in progress"
    s, statuses = make(w)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on == "Home" and w.calls == []
    assert statuses[-1]["note"] == "Connection is down, switch held: call in progress"
    assert s._next_delay == s.FAST_PROBE_INTERVAL_S
    w.block = None
    w.t += s._next_delay
    s.tick()
    assert w.on == "Office" and s.engine.last_switch is not None


def test_emergency_failed_candidate_rolls_back_and_tries_next_quickly():
    w = World({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    w.fail_probe = {"Home", "Office"}
    w.idle = False
    s, statuses = make(w, cooldown_s=900)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    s.history.add("Cafe", "cc", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on == "Home" and w.calls == ["Office", "Home"]
    assert "Office failed its test" in statuses[-1]["note"]
    assert "back on Home" in statuses[-1]["note"]
    assert s.engine.last_switch is None
    assert s._next_delay == s.FAST_PROBE_INTERVAL_S
    w.t += s._next_delay  # rollback just reconnected Home, so its short settle window applies
    s.tick()
    assert w.on == "Home" and s._next_delay == s.SETTLE_RECHECK_S
    assert statuses[-1]["note"] == "Waiting for the connection to settle"
    w.t += s._next_delay
    s.tick()
    assert w.on == "Cafe" and w.calls == ["Office", "Home", "Cafe"]
    assert s.engine.last_switch is not None


def test_settle_grace_ignores_failed_probe_after_switch_then_emergency_switches():
    w = World({"Home": BAD, "Office": GOOD, "Cafe": GOOD})
    w.idle = True
    s, statuses = make(w)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    s.history.add("Cafe", "cc", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += s.FAST_PROBE_INTERVAL_S
        s.tick()
    assert w.on == "Office" and s.engine.bad_streak == 0
    switched_at = w.t
    office_history = len(s.history.recent("Office"))
    w.fail_probe.add("Office")
    w.t = switched_at + 3
    s.tick()
    assert w.on == "Office" and statuses[-1]["state"] == "settling"
    assert statuses[-1]["note"] == "Waiting for the connection to settle"
    assert len(s.history.recent("Office")) == office_history
    assert s.engine.bad_streak == 0 and s._next_delay == s.SETTLE_RECHECK_S
    w.t = switched_at + s.SETTLE_GRACE_S + 1
    s.tick()
    assert w.on == "Cafe"
    assert "Switched to Cafe" in statuses[-1]["note"]


def test_manual_change_starts_grace_holds_switch_then_expires():
    w = World({"Home": GOOD, "Office": BAD})
    w.idle = True
    s, statuses = make(w, manual_grace_s=1800, max_tests_per_sweep=0)
    s.tick()
    assert w.on == "Home" and s._profile_seen == "Home"
    w.on = "Office"
    w.t += 60
    changed_at = w.t
    s.tick()
    assert s._in_manual_grace(w.t) and s._manual_until == changed_at + 1800
    assert s._settle_until == changed_at + s.SETTLE_GRACE_S
    for _ in range(2):
        w.t += s.cfg.probe_interval_s
        s.tick()
    assert w.on == "Office" and s.engine.bad_streak == 3
    assert statuses[-1]["note"] == "Better network found, switch held: manual network choice"
    assert s._next_delay == s.cfg.probe_interval_s
    w.t = s._manual_until + 1
    s.tick()
    assert w.on == "Home" and s._manual_until == 0.0
    assert "Switched to Home" in statuses[-1]["note"]


def test_manual_grace_skips_idle_sweep():
    w = World({"Home": GOOD, "Office": BAD, "Cafe": GOOD})
    w.idle = True
    s, _ = make(w, manual_grace_s=1800, sweep_interval_s=300, stale_after_s=3600)
    s.tick()  # idle sweep tests Office and Cafe
    assert w.calls == ["Office", "Cafe", "Home"] and w.on == "Home"
    w.on = "Office"
    w.calls.clear()
    w.t += 350  # past sweep_interval_s, still inside manual grace
    s.tick()
    assert w.calls == [] and w.on == "Office"
    assert s._in_manual_grace(w.t)


def test_emergency_override_during_manual_grace():
    w = World({"Home": GOOD, "Office": BAD})
    w.idle = True
    s, statuses = make(w, manual_grace_s=1800, max_tests_per_sweep=0, sweep_interval_s=300)
    s.tick()
    w.on = "Office"
    w.t += 60
    s.tick()
    assert s._in_manual_grace(w.t)
    w.fail_probe.add("Office")
    w.t += 60  # past settle window, still inside manual grace
    s.tick()
    assert w.on == "Home" and s._manual_until == 0.0
    assert "Switched to Home" in statuses[-1]["note"]


def test_manual_grace_zero_disables_grace():
    w = World({"Home": GOOD, "Office": BAD})
    w.idle = True
    s, statuses = make(w, manual_grace_s=0, max_tests_per_sweep=0)
    s.tick()
    w.on = "Office"
    w.t += 60
    changed_at = w.t
    s.tick()
    assert not s._in_manual_grace(w.t) and s._manual_until == changed_at
    w.t += 45
    s.tick()
    w.t += 45
    s.tick()
    assert w.on == "Home"
    assert all("manual network choice" not in st["note"] for st in statuses)


def test_undo_starts_manual_grace():
    w = World({"Home": (150, 20, 0.05, 20), "Office": GOOD})
    w.idle = True
    s, _ = make(w)
    s.tick()
    assert w.on == "Office" and s.last_switch["from"] == "Home"
    assert s.undo() is True and w.on == "Home"
    assert s._in_manual_grace(w.t)
    assert s._manual_until == w.t + s.cfg.manual_grace_s
    assert s._settle_until == w.t + s.SETTLE_GRACE_S


def test_emergency_sweep_tests_untested_alternatives_while_active():
    w = World({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    w.fail_probe = {"Home"}
    w.idle = False
    s, statuses = make(w)
    s.tick()
    assert w.on == "Office"
    assert w.calls == ["Office", "Cafe", "Office"]
    assert statuses[-1]["note"] == "Emergency test: moved to Office"
    assert s.engine.last_switch is not None
    assert s._next_delay == s.cfg.probe_interval_s


def test_emergency_sweep_continues_with_remaining_untested_on_fast_recheck():
    w = World({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    w.fail_probe = {"Home", "Office"}
    w.idle = False
    s, statuses = make(w, max_tests_per_sweep=1)
    s.tick()
    assert w.on == "Home" and w.calls == ["Office", "Home"]
    assert "checked Office; staying on Home" in statuses[-1]["note"]
    assert s._next_delay == s.FAST_PROBE_INTERVAL_S
    w.t += s._next_delay  # returning Home armed its settle window
    s.tick()
    assert w.on == "Home" and statuses[-1]["note"] == "Waiting for the connection to settle"
    w.t += s._next_delay
    s.tick()
    assert w.on == "Cafe" and w.calls == ["Office", "Home", "Cafe"]
    assert statuses[-1]["note"] == "Emergency test: moved to Cafe"
    assert s._next_delay == s.cfg.probe_interval_s


def test_scheduler_run_uses_fast_cadence_during_bad_streak():
    w = World({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, _ = make(w)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    wake = FakeWake(s, stop_after=4)
    s._wake = wake
    s.run()
    assert w.on == "Office"
    assert wake.delays == [s.FAST_PROBE_INTERVAL_S, s.FAST_PROBE_INTERVAL_S,
                           s.cfg.probe_interval_s, s.cfg.probe_interval_s]


def test_metered_pauses_speed_tests_and_idle_sweeps_with_note():
    w = World({"Home": GOOD, "Office": GOOD})
    w.idle = True
    cond = FakeConditions("metered connection")
    s, statuses = make(w, conditions=cond, speed_test_every=1)
    s.tick()
    assert w.on == "Home" and w.calls == []
    assert w.speed_flags == [False]  # requested a speed test, downgraded while paused
    assert cond.keys == ["Wi-Fi|Home|aa"]
    assert statuses[-1]["note"] == "Current network is fine; idle testing paused: metered connection"
    w.t += s.cfg.sweep_interval_s + 1
    s.tick()
    assert w.calls == [] and w.speed_flags == [False, False]
    assert "idle testing paused: metered connection" in statuses[-1]["note"]


def test_pause_does_not_override_notes_while_busy():
    w = World({"Home": GOOD, "Office": GOOD})
    w.idle = False
    s, statuses = make(w, conditions=FakeConditions("metered connection"), speed_test_every=1)
    s.tick()
    assert w.calls == [] and w.speed_flags == [False]
    assert statuses[-1]["note"] == "Current network is fine"


def test_idle_testing_resumes_as_soon_as_pause_lifts():
    w = World({"Home": GOOD, "Office": BAD})
    w.idle = True
    cond = FakeConditions("metered connection")
    s, statuses = make(w, conditions=cond, speed_test_every=1)
    s.tick()
    assert w.calls == [] and w.speed_flags == [False]
    cond.reason = None
    w.t += 45  # the paused round did not advance the sweep clock
    s.tick()
    assert w.calls == ["Office", "Home"] and w.on == "Home"
    assert w.speed_flags == [False, True, True]  # main probe + Office sweep probe
    assert "checked Office; staying on Home" in statuses[-1]["note"]


def test_degraded_switch_still_happens_when_paused_without_speed_tests():
    w = World({"Home": BAD, "Office": GOOD})
    w.idle = True
    cond = FakeConditions("battery 10%")
    s, statuses = make(w, conditions=cond, speed_test_every=1)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += s.cfg.probe_interval_s
        s.tick()
    assert w.on == "Office" and w.calls == ["Office"]
    assert w.speed_flags == [False, False, False, False]  # 3 main probes + verification probe
    assert "Switched to Office" in statuses[-1]["note"]
    assert "idle testing paused: battery 10%" in statuses[0]["note"]


def test_emergency_switch_and_sweep_run_while_paused_without_speed_tests():
    w = World({"Home": GOOD, "Office": GOOD})
    w.fail_probe = {"Home"}
    w.idle = False
    s, statuses = make(w, conditions=FakeConditions("metered connection"), speed_test_every=1)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on == "Office" and w.calls == ["Office"]
    assert w.speed_flags == [False, False]  # main probe + verification probe
    assert "Switched to Office" in statuses[-1]["note"]

    w = World({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    w.fail_probe = {"Home", "Office"}
    w.idle = False
    s, statuses = make(w, conditions=FakeConditions("battery 10%"), max_tests_per_sweep=1,
                       speed_test_every=1)
    s.tick()
    assert w.on == "Home" and w.calls == ["Office", "Home"]
    assert "checked Office; staying on Home" in statuses[-1]["note"]
    assert not any("idle testing paused" in st["note"] for st in statuses)
    for _ in range(3):
        w.t += s._next_delay
        s.tick()
        if w.on == "Cafe":
            break
    assert w.on == "Cafe"
    assert all(not flag for flag in w.speed_flags)


def test_paused_check_still_skips_speed_test_when_restricted():
    w = World({"Home": GOOD})
    s, statuses = make(w, conditions=FakeConditions("metered connection"), speed_test_every=1)
    s.tick(allow_actions=False)
    assert w.speed_flags == [False] and statuses[-1]["state"] == "paused"


def test_forced_check_invalidates_conditions():
    w = World({"Home": GOOD})
    cond = FakeConditions()
    s, _ = make(w, conditions=cond)
    s.check_now()
    wake = FakeWake(s, stop_after=1)
    s._wake = wake
    s.run()
    assert cond.invalidations == 1 and len(cond.keys) == 1
