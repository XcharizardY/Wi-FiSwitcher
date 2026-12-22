from wifipicker.config import Config
from wifipicker.decision import DecisionEngine
from wifipicker.history import History
from wifipicker.probe import ProbeResult
from wifipicker.scheduler import Scheduler
from wifipicker.scoring import sample_quality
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
        self.bssid_calls: list[tuple[str, str]] = []

    def clock(self):
        return self.t

    # wlan
    def current(self, interface=None):
        return CurrentConnection("Wi-Fi", "connected", self.on, "aa", "WPA2-Personal", 80, self.on)

    def profiles(self, interface=None):
        return [Profile(n, n, ("WPA2-Personal",)) for n in self.quality]

    def visible_networks(self, interface=None):
        return [VisibleNetwork(n, "WPA2-Personal", "CCMP", [Bss("bb", 80)]) for n in self.quality]

    def connect(self, profile, interface, timeout=20.0, bssid=None):
        self.calls.append(profile)
        self.timeouts.append(timeout)
        if bssid is not None:
            self.bssid_calls.append((profile, bssid))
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


class ApWorld(World):
    """Multi-access-point world: per-BSSID signals and BSSID-targeted connects."""

    supports_bssid = True

    def __init__(self, aps, quality=None, on="Home", on_bssid=None, idle=True):
        q = {ssid: GOOD for ssid in aps}
        q.update(quality or {})
        super().__init__(q, on)
        self.aps = {ssid: list(bsses) for ssid, bsses in aps.items()}
        self.on_bssid = on_bssid or self.aps[on][0].bssid
        self.idle = idle
        self.bssid_mode = "honor"  # honor | ignore | fail

    def _ap(self, bssid):
        for bsses in self.aps.values():
            for b in bsses:
                if b.bssid.lower() == (bssid or "").lower():
                    return b
        return None

    def current(self, interface=None):
        ap = self._ap(self.on_bssid)
        return CurrentConnection("Wi-Fi", "connected", self.on, self.on_bssid, "WPA2-Personal",
                                 ap.signal if ap is not None else 80, self.on,
                                 rx_rate_mbps=866.7, tx_rate_mbps=780.0)

    def profiles(self, interface=None):
        return [Profile(n, n, ("WPA2-Personal",)) for n in self.quality]

    def visible_networks(self, interface=None):
        return [VisibleNetwork(ssid, "WPA2-Personal", "CCMP", list(bsses))
                for ssid, bsses in self.aps.items()]

    def connect(self, profile, interface, timeout=20.0, bssid=None):
        self.calls.append(profile)
        self.timeouts.append(timeout)
        if bssid is not None:
            self.bssid_calls.append((profile, bssid))
        if profile in self.fail:
            return False
        if bssid is not None:
            if self.bssid_mode == "fail":
                return False
            if self.bssid_mode == "ignore":
                self.on = profile
                return True
            if not any(b.bssid.lower() == bssid.lower() for b in self.aps.get(profile, [])):
                return False
            self.on, self.on_bssid = profile, bssid
            return True
        self.on = profile
        bsses = self.aps.get(profile) or []
        if bsses and not any(b.bssid.lower() == self.on_bssid.lower() for b in bsses):
            self.on_bssid = bsses[0].bssid
        return True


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

    def connect(self, profile, interface, timeout=20.0, bssid=None):
        ok = super().connect(profile, interface, timeout, bssid)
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


def make_ap_world(aps=None, **kwargs):
    return ApWorld(aps or {"Home": [Bss("b1", 50, "36", "5 GHz"), Bss("b2", 80, "149", "5 GHz")]},
                   **kwargs)


def test_steers_to_stronger_ap_after_consecutive_checks():
    w = make_ap_world()
    events = []
    s, statuses = make(w, steer_checks_in_row=2)
    s._on_switch = events.append
    s._last_sweep = w.t
    s.tick()
    assert w.bssid_calls == [] and s._steer_streak == 1
    assert statuses[-1]["note"] == "Current network is fine"
    assert statuses[-1]["bssid"] == "b1" and statuses[-1]["band"] == "5 GHz"
    assert statuses[-1]["channel"] == "36" and statuses[-1].get("rssi_dbm") is None
    assert statuses[-1]["rx_rate_mbps"] == 866.7 and statuses[-1]["tx_rate_mbps"] == 780.0
    w.t += 45
    s.tick()
    assert w.bssid_calls == [("Home", "b2")] and w.on_bssid == "b2"
    assert w.calls == ["Home"]
    assert statuses[-1]["note"] == "Steered to a stronger access point (signal 50% → 80%)"
    assert statuses[-1]["bssid"] == "b2" and statuses[-1]["band"] == "5 GHz"
    assert statuses[-1]["channel"] == "149"
    assert s._settle_until == w.t + s.SETTLE_GRACE_S
    assert s.last_switch is None and events == [] and not s.undo_available()
    assert s.engine.last_switch is None
    assert len(w.speed_flags) == 2 and w.speed_flags[-1] is False  # no probe or speed test from steering


def test_steer_ignores_small_signal_gap():
    w = make_ap_world({"Home": [Bss("b1", 70, "36", "5 GHz"), Bss("b2", 85, "149", "5 GHz")]})
    s, statuses = make(w, steer_checks_in_row=1)
    s._last_sweep = w.t
    for _ in range(3):
        s.tick()
        w.t += 45
    assert w.bssid_calls == [] and w.on_bssid == "b1"
    assert statuses[-1]["note"] == "Current network is fine"


def test_steer_held_while_busy_then_runs_when_idle():
    w = make_ap_world(idle=False)
    s, statuses = make(w, steer_checks_in_row=2)
    s._last_sweep = w.t
    s.tick()
    assert w.bssid_calls == [] and statuses[-1]["note"] == "Current network is fine"
    w.t += 45
    s.tick()
    assert w.bssid_calls == []
    assert statuses[-1]["note"] == "Stronger access point found, steer held: recent keyboard or mouse input"
    assert s._steer_streak == 2
    w.idle = True
    w.t += 45
    s.tick()
    assert w.bssid_calls == [("Home", "b2")] and w.on_bssid == "b2"


def test_steer_held_during_call_or_vpn():
    w = make_ap_world()
    w.block = "call in progress"
    s, statuses = make(w, steer_checks_in_row=1)
    s._last_sweep = w.t
    s.tick()
    assert w.bssid_calls == []
    assert statuses[-1]["note"] == "Stronger access point found, steer held: call in progress"


def test_steer_held_during_manual_grace_then_expires():
    w = make_ap_world()
    s, statuses = make(w, steer_checks_in_row=1)
    s._last_sweep = w.t
    s._start_manual_grace(w.t)
    s.tick()
    assert w.bssid_calls == []
    assert statuses[-1]["note"] == "Stronger access point found, steer held: manual network choice"
    w.t = s._manual_until + 1
    s.tick()
    assert w.bssid_calls == [("Home", "b2")] and w.on_bssid == "b2"


def test_steer_prefers_5ghz_and_waits_for_cooldown_before_next_steer():
    w = ApWorld({"Home": [Bss("b1", 30, "36", "5 GHz"),
                          Bss("b2", 55, "40", "5 GHz"),
                          Bss("b3", 90, "6", "2.4 GHz")]}, on_bssid="b1", idle=True)
    s, statuses = make(w, steer_checks_in_row=1, steer_cooldown_s=600)
    s._last_sweep = w.t
    s.tick()
    assert w.on_bssid == "b2" and w.bssid_calls == [("Home", "b2")]
    steer_at = w.t
    w.t += 45
    s.tick()
    assert w.on_bssid == "b2" and w.bssid_calls == [("Home", "b2")]
    assert statuses[-1]["note"] == "Current network is fine"
    w.t = steer_at + 600
    s.tick()
    assert w.on_bssid == "b3"
    assert w.bssid_calls == [("Home", "b2"), ("Home", "b3")]
    assert statuses[-1]["note"] == "Steered to a stronger access point (signal 55% → 90%)"


def test_ignored_and_failed_steer_targets_are_benched():
    w = make_ap_world()
    w.bssid_mode = "ignore"
    s, statuses = make(w, steer_checks_in_row=1, steer_cooldown_s=600)
    s._last_sweep = w.t
    s.tick()
    assert w.bssid_calls == [("Home", "b2")] and w.on_bssid == "b1"
    assert statuses[-1]["note"] == "Could not steer to a stronger access point (signal 50% → 80%)"
    assert s._steer_benched_until == {"b2": w.t + 600}
    assert s._steer_cooldown_until == w.t + 600
    w.t += 45
    s.tick()
    assert w.bssid_calls == [("Home", "b2")]
    assert statuses[-1]["note"] == "Current network is fine"
    w.bssid_mode = "honor"
    w.t = s._steer_cooldown_until
    s.tick()
    assert w.bssid_calls == [("Home", "b2"), ("Home", "b2")]
    assert w.on_bssid == "b2"
    assert statuses[-1]["note"] == "Steered to a stronger access point (signal 50% → 80%)"

    w = make_ap_world()
    w.bssid_mode = "fail"
    s, statuses = make(w, steer_checks_in_row=1, steer_cooldown_s=600)
    s._last_sweep = w.t
    s.tick()
    assert w.bssid_calls == [("Home", "b2")] and w.on_bssid == "b1"
    assert statuses[-1]["note"] == "Could not steer to a stronger access point (signal 50% → 80%)"
    assert "b2" in s._steer_benched_until


def test_netsh_backend_skips_ap_steering():
    w = make_ap_world()
    w.supports_bssid = False
    s, statuses = make(w, steer_checks_in_row=1)
    s._last_sweep = w.t
    s.tick()
    assert w.bssid_calls == [] and w.on_bssid == "b1"
    assert statuses[-1]["note"] == "Current network is fine"


def test_paused_check_does_not_steer():
    w = make_ap_world()
    s, statuses = make(w, steer_checks_in_row=1)
    s._last_sweep = w.t
    s.tick(allow_actions=False)
    assert w.bssid_calls == [] and statuses[-1]["state"] == "paused"


def test_emergency_ssid_switch_takes_priority_and_never_steers():
    w = ApWorld({"Home": [Bss("b1", 50, "36", "5 GHz"), Bss("b2", 99, "149", "5 GHz")],
                 "Office": [Bss("c1", 80, "6", "2.4 GHz")]}, idle=True)
    w.fail_probe = {"Home"}
    s, statuses = make(w, steer_checks_in_row=1)
    s._last_sweep = w.t
    s.history.add("Office", "c1", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on == "Office" and w.bssid_calls == []
    assert "Switched to Office" in statuses[-1]["note"]


def test_ssid_switch_takes_priority_over_steering_on_same_tick():
    w = ApWorld({"Home": [Bss("b1", 50, "36", "5 GHz"), Bss("b2", 99, "149", "5 GHz")],
                 "Office": [Bss("c1", 80, "6", "2.4 GHz")]},
                quality={"Home": BAD, "Office": GOOD}, idle=True)
    s, statuses = make(w, steer_checks_in_row=1, bad_checks_in_row=1)
    s._last_sweep = w.t
    s.history.add("Office", "c1", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on == "Office" and w.bssid_calls == []
    assert "Switched to Office" in statuses[-1]["note"]


def test_steer_arms_settle_window_and_rechecks():
    w = make_ap_world()
    s, statuses = make(w, steer_checks_in_row=1)
    s._last_sweep = w.t
    s.tick()
    assert w.on_bssid == "b2"
    steered_at = w.t
    history_len = len(s.history.recent("Home"))
    w.fail_probe = {"Home"}
    w.t = steered_at + 3
    s.tick()
    assert statuses[-1]["state"] == "settling"
    assert statuses[-1]["note"] == "Waiting for the connection to settle"
    assert statuses[-1]["bssid"] == "b2"
    assert s._next_delay == s.SETTLE_RECHECK_S
    assert len(s.history.recent("Home")) == history_len
    assert w.bssid_calls == [("Home", "b2")]
    w.fail_probe = set()
    w.t = steered_at + s.SETTLE_GRACE_S + 1
    s.tick()
    assert statuses[-1]["state"] == "good"


def test_steer_skipped_on_tick_that_runs_idle_sweep():
    w = ApWorld({"Home": [Bss("b1", 50, "36", "5 GHz"), Bss("b2", 80, "149", "5 GHz")],
                 "Office": [Bss("c1", 70, "6", "2.4 GHz")]}, idle=True)
    s, statuses = make(w, steer_checks_in_row=1)
    s.tick()  # idle sweep is due (last sweep never ran): tests Office and returns to Home
    assert w.calls == ["Office", "Home"] and w.bssid_calls == []
    assert "checked Office; staying on Home" in statuses[-1]["note"]
    assert w.on_bssid == "b1"
    w.t += 45
    s.tick()
    assert w.bssid_calls == [("Home", "b2")] and w.on_bssid == "b2"


def test_emergency_without_alternative_never_steers():
    w = ApWorld({"Home": [Bss("b1", 40, "36", "5 GHz"), Bss("b2", 95, "149", "5 GHz")]}, idle=True)
    w.fail_probe = {"Home"}
    s, statuses = make(w, steer_checks_in_row=1)
    s._last_sweep = w.t
    s.tick()
    assert w.bssid_calls == [] and w.on_bssid == "b1"
    assert "Steered" not in statuses[-1]["note"] and "steer held" not in statuses[-1]["note"]
    assert s._steer_streak == 0 and w.speed_flags == [True]  # no speed test during emergency probe


def test_steer_disabled_in_config():
    w = make_ap_world()
    s, statuses = make(w, steer_checks_in_row=1, steer_same_ssid=False)
    s._last_sweep = w.t
    s.tick()
    assert w.bssid_calls == [] and w.on_bssid == "b1"
    assert statuses[-1]["note"] == "Current network is fine"


def test_steer_streak_restarts_when_the_best_target_changes():
    w = ApWorld({"Home": [Bss("b1", 30), Bss("b2", 60), Bss("b3", 90)]}, idle=True)
    s, statuses = make(w, steer_checks_in_row=2)
    s._last_sweep = w.t
    s.tick()
    assert s._steer_pair == ("b1", "b3") and s._steer_streak == 1
    w.aps["Home"] = [Bss("b1", 30), Bss("b2", 60)]
    w.t += 45
    s.tick()
    assert s._steer_pair == ("b1", "b2") and s._steer_streak == 1
    assert w.bssid_calls == [] and w.on_bssid == "b1"
    w.t += 45
    s.tick()
    assert w.bssid_calls == [("Home", "b2")] and w.on_bssid == "b2"
    assert statuses[-1]["note"] == "Steered to a stronger access point (signal 30% → 60%)"


def test_ap_status_includes_rssi_band_channel_and_rates():
    cur = CurrentConnection("Wi-Fi", "connected", "Home", "aa", "WPA2-Personal", 60, "Home",
                            rx_rate_mbps=866.7, tx_rate_mbps=780.0)
    bss = Bss("AA", 60, "36", "5 GHz", -52, width_mhz=80, phy="Wi-Fi 6",
              max_rate_mbps=1200.0, vendor="Acme", model="AP-1", features=("802.11k",),
              channel_utilization=30, station_count=5)
    visible = [VisibleNetwork("Home", bsses=[bss]),
               VisibleNetwork("Neighbor", bsses=[Bss("cc", 40, "36", "5 GHz", -70)])]
    assert Scheduler._ap_status(cur, visible) == {
        "bssid": "aa", "rx_rate_mbps": 866.7, "tx_rate_mbps": 780.0,
        "band": "5 GHz", "channel": "36", "bssid_congestion": 2, "rssi_dbm": -52,
        "width_mhz": 80, "phy": "Wi-Fi 6", "max_rate_mbps": 1200.0, "vendor": "Acme",
        "model": "AP-1", "features": ("802.11k",), "channel_utilization": 30,
        "station_count": 5,
    }
    assert Scheduler._ap_status(CurrentConnection("Wi-Fi", "disconnected")) == {}


def test_pending_return_retries_after_temporary_connect_failure():
    w = World({"Home": GOOD, "Office": GOOD})
    w.on = "Office"
    s, statuses = make(w)
    s._profile_seen = "Office"
    s._pending_return = {"from": "Office", "to": "Home"}
    w.fail = {"Home"}
    s.tick()
    assert w.on == "Office" and s._pending_return == {"from": "Office", "to": "Home"}
    assert w.calls == ["Home"]
    assert statuses[-1]["note"] == "Could not return to Home; will retry"
    assert s._next_delay == s.FAST_PROBE_INTERVAL_S

    w.fail.clear()
    s.tick()
    assert w.on == "Home" and s._pending_return is None
    assert w.calls == ["Home", "Home"]
    assert s._profile_seen == "Home"


def test_pending_return_waits_for_block_then_returns():
    w = World({"Home": GOOD, "Office": GOOD})
    w.on = "Office"
    s, statuses = make(w)
    s._profile_seen = "Office"
    s._pending_return = {"from": "Office", "to": "Home"}
    w.block = "call in progress"
    s.tick()
    assert w.on == "Office" and w.calls == []
    assert s._pending_return == {"from": "Office", "to": "Home"}
    assert statuses[-1]["note"] == "Return to Home held: call in progress"
    assert s._next_delay == s.FAST_PROBE_INTERVAL_S

    w.block = None
    s.tick()
    assert w.on == "Home" and s._pending_return is None
    assert w.calls == ["Home"]


def test_pending_return_is_dropped_when_user_manually_changes_network():
    w = World({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    w.on = "Office"
    s, _ = make(w)
    s._profile_seen = "Office"
    s._pending_return = {"from": "Office", "to": "Home"}
    w.on = "Cafe"
    s.tick()
    assert s._pending_return is None
    assert w.on == "Cafe" and w.calls == []
    assert s._in_manual_grace(w.t)
    assert s._manual_until == w.t + s.cfg.manual_grace_s


def test_sweep_preserves_pending_return_when_return_connect_fails_then_retries():
    w = World({"Home": GOOD, "Office": GOOD})
    w.idle = True
    w.fail = {"Home"}
    s, statuses = make(w)
    s.tick()
    assert w.on == "Office"
    assert w.calls == ["Office", "Home"]
    assert s._pending_return == {"from": "Office", "to": "Home"}
    assert statuses[-1]["note"] == "Idle test: return to Home pending; will retry"
    assert s._profile_seen == "Office"

    w.fail.clear()
    s.tick()
    assert w.on == "Home" and s._pending_return is None
    assert w.calls == ["Office", "Home", "Home"]
    assert s.history.last("Home").ok is True


def test_confirm_mode_recommends_then_confirms_and_records_switch():
    w = World({"Home": BAD, "Office": GOOD, "Cafe": GOOD})
    w.idle = True
    s, statuses = make(w, mode="confirm", bad_checks_in_row=3, cooldown_s=0)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += 45
        s.tick()
    assert w.on == "Home" and w.calls == []
    assert statuses[-1]["note"].startswith("Confirm switch: ")
    rec = s.snapshot()["recommendation"]
    assert rec["profile"] == "Office" and rec["ssid"] == "Office"
    assert rec["emergency"] is False and rec["mode"] == "confirm"
    assert rec["from"] == "Home"
    snapshot = s.snapshot()
    decision = snapshot["decision"]
    assert decision["mode"] == "confirm" and decision["target"] == "Office"
    assert decision["will_switch"] is False
    candidates = {row["profile"]: row for row in decision["candidates"]}
    assert candidates["Office"]["status"] == "eligible"
    assert candidates["Cafe"]["status"] == "not tested yet"
    assert candidates["Office"]["score"] > 0 and candidates["Cafe"]["score"] is None

    w.t += 45
    s.tick()
    assert s.snapshot()["recommendation"]["id"] == rec["id"]
    assert w.calls == []

    s.request_confirm("Office")
    s._process_commands()
    assert w.on == "Office" and w.calls == ["Office"]
    assert s._recommendation is None and s.snapshot()["recommendation"] is None
    assert statuses[-1]["note"].startswith("Switched to Office")
    assert s.last_switch["kind"] == "confirmed"
    assert s.last_switch["from"] == "Home" and s.last_switch["to"] == "Office"
    switches = s.history.recent_switches()
    assert len(switches) == 1 and switches[0]["kind"] == "confirmed"
    assert switches[0]["why"] == "confirmed recommendation"
    assert s.snapshot()["counts"]["switches"] == 1
    assert s.engine.last_switch is not None

    s._cmd_confirm()
    assert statuses[-1]["note"] == "No matching switch recommendation"


def test_confirm_mode_emergency_switches_without_confirmation():
    w = World({"Home": GOOD, "Office": GOOD})
    w.fail_probe = {"Home"}
    w.idle = False
    s, statuses = make(w, mode="confirm")
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on == "Office" and w.calls == ["Office"]
    assert s._recommendation is None
    assert statuses[-1]["note"].startswith("Switched to Office")
    switches = s.history.recent_switches()
    assert len(switches) == 1 and switches[0]["kind"] == "network"
    assert switches[0]["why"] == "connection was down"


def test_confirm_mode_skips_idle_sweeps_and_access_point_steering():
    w = ApWorld({"Home": [Bss("b1", 50, "36", "5 GHz"), Bss("b2", 90, "149", "5 GHz")],
                 "Office": [Bss("c1", 60, "6", "2.4 GHz")]}, idle=True)
    s, _ = make(w, mode="confirm", steer_checks_in_row=1)
    s.tick()
    assert w.calls == [] and w.bssid_calls == []
    assert s._last_sweep == 0.0
    assert w.on == "Home" and w.on_bssid == "b1"


def test_confirm_command_rejects_stale_or_mismatched_recommendation():
    w = World({"Home": BAD, "Office": GOOD, "Cafe": GOOD})
    w.idle = True
    s, statuses = make(w, mode="confirm", cooldown_s=0)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += 45
        s.tick()
    rec = s.snapshot()["recommendation"]
    assert rec["profile"] == "Office"
    s._cmd_confirm("Cafe")
    assert statuses[-1]["note"] == "No matching switch recommendation"
    assert s.snapshot()["recommendation"]["id"] == rec["id"] and w.calls == []

    w.on = "Cafe"
    s._cmd_confirm("Office")
    assert statuses[-1]["note"] == "Recommendation is no longer current"
    assert s.snapshot()["recommendation"] is None and w.calls == []


def test_manual_mode_only_recommends_even_for_emergencies_and_can_dismiss():
    w = World({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, statuses = make(w, mode="manual", cooldown_s=0)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += 45
        s.tick()
    assert w.on == "Home" and w.calls == []
    snapshot = s.snapshot()
    rec = snapshot["recommendation"]
    assert rec["profile"] == "Office" and rec["emergency"] is False
    assert statuses[-1]["note"].startswith("Manual mode: Recommendation — ")
    assert snapshot["decision"]["mode"] == "manual"
    assert snapshot["decision"]["will_switch"] is False

    w.fail_probe.add("Home")
    w.t += 45
    s.tick()
    assert w.on == "Home" and w.calls == []
    snapshot = s.snapshot()
    emergency_rec = snapshot["recommendation"]
    assert emergency_rec["profile"] == "Office" and emergency_rec["emergency"] is True
    assert emergency_rec["id"] != rec["id"]
    assert "Manual mode: Emergency recommendation — " in snapshot["status"]["note"]
    assert snapshot["decision"]["will_switch"] is False

    s.request_dismiss_recommendation()
    s._process_commands()
    assert s.snapshot()["recommendation"] is None
    assert statuses[-1]["note"] == "Switch recommendation dismissed"


def test_manual_mode_disables_idle_sweep_and_access_point_steering():
    w = ApWorld({"Home": [Bss("b1", 50, "36", "5 GHz"), Bss("b2", 90, "149", "5 GHz")],
                 "Office": [Bss("c1", 60, "6", "2.4 GHz")]}, idle=True)
    s, statuses = make(w, mode="manual", steer_checks_in_row=1)
    s.tick()
    assert w.calls == [] and w.bssid_calls == []
    assert s._last_sweep == 0.0
    assert statuses[-1]["note"] == "Current network is fine"


def test_pinned_network_holds_non_emergency_switch_and_steering():
    w = World({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, statuses = make(w, pinned_network="Home", cooldown_s=0)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += 45
        s.tick()
    assert w.on == "Home" and w.calls == []
    assert statuses[-1]["note"] == "Better network found, switch held: pinned network"
    snapshot = s.snapshot()
    assert snapshot["pinned_network"] == "Home"
    assert snapshot["decision"]["pinned"] is True
    assert snapshot["decision"]["will_switch"] is False
    assert snapshot["recommendation"] is None

    w = make_ap_world()
    s, statuses = make(w, pinned_network="Home", steer_checks_in_row=1)
    s._last_sweep = w.t
    s.tick()
    assert w.on_bssid == "b1" and w.bssid_calls == []
    assert statuses[-1]["note"] == "Stronger access point found, steer held: pinned network"


def test_emergency_moves_from_pinned_network_but_pin_does_not_force_return():
    w = World({"Home": GOOD, "Office": GOOD})
    w.fail_probe = {"Home"}
    s, statuses = make(w, pinned_network="Home")
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on == "Office" and w.calls == ["Office"]
    assert statuses[-1]["note"].startswith("Switched to Office")
    assert s.snapshot()["pinned_network"] == "Home"

    w.fail_probe = set()
    s._last_sweep = w.t
    w.t += 45
    s.tick()
    assert w.on == "Office" and w.calls == ["Office"]
    assert s.snapshot()["pinned_network"] == "Home"


def test_mode_pin_pause_and_temporary_pause_commands_persist_and_publish():
    w = make_ap_world()
    changes, snapshots = [], []
    cfg = Config()
    s = Scheduler(cfg, w, History(":memory:"), DecisionEngine(cfg, w.clock), w,
                  probe_fn=w.probe, clock=w.clock, on_snapshot=snapshots.append,
                  on_config_change=lambda: changes.append((cfg.mode, cfg.pinned_network, cfg.paused)))
    s._steer_pair, s._steer_streak = ("b1", "b2"), 2
    s.request_set_mode("automatic")
    s._process_commands()
    assert changes == [] and s._steer_pair == ("b1", "b2") and s._steer_streak == 2

    s.request_set_mode("confirm")
    s.request_set_pin("Home")
    s._process_commands()
    assert cfg.mode == "confirm" and cfg.pinned_network == "Home"
    assert changes == [("confirm", "", False), ("confirm", "Home", False)]
    assert snapshots[-1]["mode"] == "confirm"
    assert snapshots[-1]["pinned_network"] == "Home"
    assert s._steer_pair is None and s._steer_streak == 0

    s._steer_pair, s._steer_streak = ("b1", "b2"), 2
    s.request_set_mode("manual")
    s._process_commands()
    assert cfg.mode == "manual" and s._steer_pair is None and s._steer_streak == 0
    assert changes[-1][0] == "manual" and snapshots[-1]["mode"] == "manual"

    changes.clear()
    s.request_set_mode("manual")
    s.request_set_mode("turbo")
    s.request_set_pin("Home")
    s.request_set_pin("bad\nname")
    s._process_commands()
    assert cfg.mode == "manual" and cfg.pinned_network == "Home"
    assert changes == []

    s.request_set_pin("")
    s._process_commands()
    assert cfg.pinned_network == "" and changes == [("manual", "", False)]
    assert snapshots[-1]["pinned_network"] == ""

    before = len(snapshots)
    s.request_snapshot()
    s.submit_command("unknown_command")
    s._process_commands()
    assert len(snapshots) == before + 1

    s.request_temporary_pause(300)
    s._process_commands()
    until = w.t + 300
    snapshot = s.snapshot()
    assert s.temporary_pause_until() == until
    assert snapshot["temp_pause_until"] == until
    assert snapshot["pause_remaining_s"] == 300
    assert snapshot["paused"] is False and snapshot["any_pause"] is True
    assert s._temporary_pause_active(w.t + 299)
    assert not s._temporary_pause_active(until)
    s._expire_temporary_pause(until)
    assert s.temporary_pause_until() is None

    s.request_temporary_pause(120)
    s._process_commands()
    s.request_set_paused(True)
    s._process_commands()
    assert cfg.paused is True and s.temporary_pause_until() is None
    snapshot = s.snapshot()
    assert snapshot["paused"] is True and snapshot["any_pause"] is True
    assert snapshot["temp_pause_until"] is None
    assert changes[-1] == ("manual", "", True)

    s.request_set_paused(False)
    s._process_commands()
    assert cfg.paused is False and s.snapshot()["any_pause"] is False
    assert changes[-1] == ("manual", "", False)


def test_run_loop_respects_temporary_pause_and_forced_check_does_not_switch():
    w = World({"Home": GOOD, "Office": GOOD})
    w.idle = True
    s, statuses = make(w)
    s.set_temporary_pause(60, now=w.t)
    wake = FakeWake(s, stop_after=2)
    s._wake = wake
    s.run()
    assert s._ticks == 0 and w.calls == []
    assert statuses[-1]["state"] == "paused"
    assert statuses[-1]["note"] == "Temporarily paused"
    assert wake.delays == [s.cfg.probe_interval_s, s.cfg.probe_interval_s]

    s, statuses = make(w)
    s.set_temporary_pause(60, now=w.t)
    s.check_now()
    wake = FakeWake(s, stop_after=1)
    s._wake = wake
    s.run()
    assert s._ticks == 1 and w.calls == []
    assert statuses[-1]["note"] == "Paused (checked only)"
    assert s._temporary_pause_active(w.t)


def test_run_loop_paused_status_preserves_last_connection_details():
    w = World({"Home": GOOD, "Office": GOOD})
    s, statuses = make(w)
    s.tick()
    connected = statuses[-1]
    assert connected["state"] == "good" and connected["ssid"] == "Home"

    s.cfg.paused = True
    wake = FakeWake(s, stop_after=1)
    s._wake = wake
    s.run()
    paused = statuses[-1]
    assert paused["state"] == "paused" and paused["note"] == "Paused"
    assert paused["ssid"] == "Home" and paused["profile"] == "Home"
    assert paused["quality"] == connected["quality"] and paused["signal"] == connected["signal"]
    assert "temp_pause_until" not in paused
    assert wake.delays == [s.cfg.probe_interval_s]


def test_snapshot_contains_ap_metadata_congestion_measured_quality_and_history():
    b1 = Bss("b1", 55, "36", "5 GHz", -55, width_mhz=80, phy="Wi-Fi 6",
             max_rate_mbps=1200.0, vendor="Acme", model="AP-1",
             features=("802.11k", "802.11r"), channel_utilization=30, station_count=5)
    b2 = Bss("b2", 85, "149", "5 GHz", -45, width_mhz=160, phy="Wi-Fi 6E",
             max_rate_mbps=2400.0, vendor="Acme", model="AP-2",
             features=("802.11k",), channel_utilization=10, station_count=2)
    neighbor = Bss("n1", 40, "36", "5 GHz", -75)
    w = ApWorld({"Home": [b1, b2], "Neighbor": [neighbor]}, idle=False)
    w.backend = "wlanapi"
    s, _ = make(w)
    s.history.add("Home", "b2", ProbeResult(w.t - 5, True, *GOOD, False))
    s.history.add_switch({"ts": w.t - 3, "kind": "network", "from": "Home", "to": "Office",
                          "from_bssid": "b1", "to_bssid": "o1", "old_score": 30,
                          "new_quality": 90, "why": "idle test found better"})
    s.tick()
    snap = s.snapshot()
    assert snap["backend"] == "wlanapi" and snap["mode"] == "automatic"
    assert snap["counts"]["results"] >= 2 and snap["counts"]["switches"] == 1

    status = snap["status"]
    assert status["state"] == "good" and status["profile"] == "Home"
    assert status["bssid"] == "b1"
    for key, expected in {
        "band": "5 GHz", "channel": "36", "bssid_congestion": 2, "rssi_dbm": -55,
        "width_mhz": 80, "phy": "Wi-Fi 6", "max_rate_mbps": 1200.0, "vendor": "Acme",
        "model": "AP-1", "features": ("802.11k", "802.11r"),
        "channel_utilization": 30, "station_count": 5,
    }.items():
        assert status[key] == expected, key

    visible = {n["ssid"]: n for n in snap["visible"]}
    home_bss = {b["bssid"]: b for b in visible["Home"]["bsses"]}
    first, second = home_bss["b1"], home_bss["b2"]
    assert first["measured_quality"] > 0 and first["measured_ok"] is True
    assert first["measured_at"] == w.t
    expected_b2 = round(sample_quality(ProbeResult(w.t - 5, True, *GOOD, False)), 1)
    assert second["measured_quality"] == expected_b2
    assert second["measured_at"] == w.t - 5 and second["measured_ok"] is True
    assert second["width_mhz"] == 160 and second["phy"] == "Wi-Fi 6E"
    assert second["max_rate_mbps"] == 2400.0 and second["features"] == ["802.11k"]
    assert first["bssid_congestion"] == 2 and second["bssid_congestion"] == 1
    assert visible["Neighbor"]["bsses"][0]["bssid_congestion"] == 2

    assert snap["switches"][0]["kind"] == "network"
    assert snap["switches"][0]["from_bssid"] == "b1" and snap["switches"][0]["to_bssid"] == "o1"
    assert snap["history"][0]["network"] == "Home"
    assert snap["decision"]["current_profile"] == "Home"
    assert snap["decision"]["will_switch"] is False


def test_steering_uses_measured_quality_and_skips_recently_failed_ap():
    w = ApWorld({"Home": [Bss("b1", 50, "36", "5 GHz"),
                          Bss("b2", 95, "149", "5 GHz"),
                          Bss("b3", 75, "40", "5 GHz")]}, idle=True)
    s, statuses = make(w, steer_checks_in_row=1)
    s._last_sweep = w.t
    s.history.add("Home", "b2", ProbeResult.failed("connection test failed", w.t - 10))
    s.history.add("Home", "b3", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on_bssid == "b3" and w.bssid_calls == [("Home", "b3")]
    note = statuses[-1]["note"]
    assert note.startswith("Steered to a stronger access point (signal 50% → 75%; measured quality ")
    assert "advertised channel utilization" not in note
    switches = s.history.recent_switches()
    last = switches[0]
    assert last["kind"] == "ap_steer" and last["from"] == last["to"] == "Home"
    assert last["from_bssid"] == "b1" and last["to_bssid"] == "b3"
    assert "signal 50% → 75%" in last["why"] and "measured quality" in last["why"]
    assert s.last_switch is None and not s.undo_available()


def test_steering_skips_candidate_measured_worse_than_current_ap():
    w = ApWorld({"Home": [Bss("b1", 60, "36", "5 GHz"),
                          Bss("b2", 95, "149", "5 GHz")]}, idle=True)
    s, statuses = make(w, steer_checks_in_row=1)
    s._last_sweep = w.t
    s.history.add("Home", "b2", ProbeResult(w.t - 10, True, *BAD, False))
    s.tick()
    assert w.on_bssid == "b1" and w.bssid_calls == []
    assert statuses[-1]["note"] == "Current network is fine"
    assert s._steer_streak == 0 and not s.history.recent_switches()


def test_scheduler_prunes_results_and_switches_periodically():
    w = World({"Home": GOOD})
    s, _ = make(w, history_keep_days=1)
    now = w.t
    s.history.add("Home", "aa", ProbeResult(now - 2 * 86400, True, *GOOD, False))
    s.history.add("Home", "aa", ProbeResult(now - 10, True, *GOOD, False))
    s.history.add_switch({"ts": now - 2 * 86400, "kind": "network", "from": "Home", "to": "Office"})
    s.history.add_switch({"ts": now - 5, "kind": "manual", "from": "Home", "to": "Cafe"})
    assert s.history.counts() == {"results": 2, "switches": 2}
    s._maybe_prune_history()
    assert s._last_history_prune == now
    assert s.history.counts() == {"results": 1, "switches": 1}

    s.history.add("Home", "aa", ProbeResult(now - 2 * 86400, True, *GOOD, False))
    w.t = now + 100
    s._maybe_prune_history()
    assert s.history.counts()["results"] == 2 and s._last_history_prune == now

    w.t = now + s.HISTORY_PRUNE_INTERVAL_S
    s._maybe_prune_history()
    assert s.history.counts() == {"results": 1, "switches": 1}
    assert s._last_history_prune == w.t


def test_manual_connect_command_records_access_point_and_undo_history():
    b1, b2, o1, c1 = (Bss("b1", 60, "36", "5 GHz"), Bss("b2", 80, "149", "5 GHz"),
                      Bss("o1", 70, "6", "2.4 GHz"), Bss("c1", 60, "11", "2.4 GHz"))
    w = ApWorld({"Home": [b1, b2], "Office": [o1], "Cafe": [c1]}, on="Home",
                on_bssid="b1", idle=False)
    s, statuses = make(w, mode="manual")

    s._cmd_connect(profile="Home", bssid="b2")
    assert w.on == "Home" and w.on_bssid == "b2"
    assert w.bssid_calls == [("Home", "b2")]
    assert statuses[-1]["note"] == "Connected to access point b2"
    assert s._in_manual_grace(w.t)
    assert s.last_switch is None
    last = s.history.recent_switches()[0]
    assert last["kind"] == "manual_ap" and last["from_bssid"] == "b1"
    assert last["to_bssid"] == "b2" and last["why"] == "manual access point selection"

    s._cmd_connect(profile="Office")
    assert w.on == "Office" and w.on_bssid == "o1"
    assert statuses[-1]["note"] == "Connected to Office"
    last = s.history.recent_switches()[0]
    assert last["kind"] == "manual" and last["from"] == "Home" and last["to"] == "Office"
    assert last["from_bssid"] == "b2" and last["to_bssid"] == "o1"
    assert last["why"] == "manual selection"
    assert s.undo_available() and s.last_switch["kind"] == "manual"

    switch_count = s.history.counts()["switches"]
    w.fail = {"Cafe"}
    s._cmd_connect(profile="Cafe")
    assert w.on == "Office"
    assert statuses[-1]["state"] == "error"
    assert statuses[-1]["note"] == "Could not connect to Cafe"
    assert s.history.counts()["switches"] == switch_count
    assert s._profile_seen == "Office" and s._pending_return is None

    s._cmd_connect(profile="")
    assert statuses[-1]["note"] == "No saved network selected"

    assert s.undo() is True
    assert w.on == "Home" and w.on_bssid == "b1"
    undo = s.history.recent_switches()[0]
    assert undo["kind"] == "undo" and undo["from"] == "Office" and undo["to"] == "Home"
    assert undo["from_bssid"] == "o1" and undo["to_bssid"] == "b1"
    assert undo["why"] == "undo last switch"
    assert s._in_manual_grace(w.t)


def test_pinned_target_is_never_selected_or_tested_by_normal_decisions():
    w = World({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, statuses = make(w, pinned_network="Office", cooldown_s=0)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += 45
        s.tick()
    assert w.on == "Home" and w.calls == []
    snapshot = s.snapshot()
    assert snapshot["recommendation"] is None
    rows = {row["profile"]: row for row in snapshot["decision"]["candidates"]}
    assert rows["Office"]["score"] is None
    assert rows["Office"]["status"] == "pinned network; never selected automatically"
    assert statuses[-1]["state"] == "bad"


def test_pinned_target_is_never_selected_or_swept_in_emergency():
    w = World({"Home": GOOD, "Office": GOOD})
    w.fail_probe = {"Home"}
    w.idle = False
    s, statuses = make(w, pinned_network="Office")
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    s.tick()
    assert w.on == "Home" and w.calls == []
    assert statuses[-1]["note"] == "Current network is bad, no tested alternative yet"
    rows = {row["profile"]: row for row in s.snapshot()["decision"]["candidates"]}
    assert rows["Office"]["status"] == "pinned network; never selected automatically"

    w2 = World({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    w2.fail_probe = {"Home"}
    w2.idle = False
    s2, statuses2 = make(w2, pinned_network="Office")
    s2.history.add("Office", "bb", ProbeResult(w2.t - 10, True, *GOOD, False))
    s2.tick()
    assert "Office" not in w2.calls
    assert w2.on == "Cafe" and w2.calls == ["Cafe"]
    assert statuses2[-1]["note"] == "Emergency test: moved to Cafe"


def test_pin_change_clears_any_pending_recommendation():
    w = World({"Home": BAD, "Office": GOOD, "Cafe": GOOD})
    w.idle = True
    s, _ = make(w, mode="confirm", cooldown_s=0)
    s._last_sweep = w.t
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += 45
        s.tick()
    assert s.snapshot()["recommendation"]["profile"] == "Office"

    s._cmd_set_pin("Cafe")
    assert s.cfg.pinned_network == "Cafe"
    assert s.snapshot()["recommendation"] is None

    s.tick()  # bad streak is already full; creates a fresh recommendation
    assert s.snapshot()["recommendation"]["profile"] == "Office"
    s._cmd_set_pin("Office")
    assert s.cfg.pinned_network == "Office"
    assert s.snapshot()["recommendation"] is None and w.calls == []


def test_manual_connect_and_undo_can_target_a_pinned_network():
    w = World({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    s, statuses = make(w, pinned_network="Office")
    s._cmd_connect(profile="Office")
    assert w.on == "Office" and w.calls == ["Office"]
    assert statuses[-1]["note"] == "Connected to Office"

    s._cmd_connect(profile="Home")
    assert w.on == "Home" and s.undo_available()
    assert s.undo() is True
    assert w.on == "Office" and w.calls == ["Office", "Home", "Office"]


def test_confirm_rechecks_pin_status_at_execution_time():
    w = World({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, statuses = make(w, mode="confirm", cooldown_s=0)
    s._last_sweep = w.t
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += 45
        s.tick()
    assert s.snapshot()["recommendation"]["profile"] == "Office"

    s.cfg.pinned_network = "Home"
    s._cmd_confirm()
    assert statuses[-1]["note"] == "Recommendation is no longer eligible: current network is now pinned"
    assert s.snapshot()["recommendation"] is None and w.calls == []

    s.cfg.pinned_network = ""
    s.tick()
    assert s.snapshot()["recommendation"]["profile"] == "Office"
    s.cfg.pinned_network = "Office"
    s._cmd_confirm()
    assert statuses[-1]["note"] == "Recommendation is no longer eligible: target is now pinned"
    assert s.snapshot()["recommendation"] is None and w.calls == []


class StoppableWorld(World):
    def __init__(self, quality, on="Home"):
        super().__init__(quality, on)
        self.stop_check = None
        self.stop_values: list[bool] = []

    def bind_stop_checker(self, check):
        self.stop_check = check

    def connect(self, profile, interface, timeout=20.0, bssid=None):
        if self.stop_check is not None:
            self.stop_values.append(bool(self.stop_check()))
        return super().connect(profile, interface, timeout, bssid)


def test_scheduler_binds_stop_checker_and_cleanup_restore_ignores_stop():
    w = StoppableWorld({"Home": GOOD, "Office": GOOD})
    s, _ = make(w)
    assert w.stop_check is not None and w.stop_check() is False
    s.stop()
    assert w.stop_check() is True

    w.on = "Office"
    s._pending_return = {"from": "Office", "to": "Home"}
    s._cleanup_on_exit()
    assert w.on == "Home" and w.stop_values == [False]
    assert s._cleaning_up is False and s._pending_return is None
    assert w.stop_check() is True


def test_requested_commands_queue_until_scheduler_processes_them():
    w = World({"Home": GOOD, "Office": GOOD})
    s, statuses = make(w, mode="manual")
    s.request_connect("Office")
    assert w.calls == [] and w.on == "Home"
    s._process_commands()
    assert w.calls == ["Office"] and w.on == "Office"
    assert statuses[-1]["note"] == "Connected to Office"

    s.request_undo()
    assert w.on == "Office"
    s._process_commands()
    assert w.calls == ["Office", "Home"] and w.on == "Home"
    assert statuses[-1]["note"] == "Undone: back on Home"

    s.request_connect("Office")
    s.stop()
    s._process_commands()
    assert w.calls == ["Office", "Home"] and w.on == "Home"


def test_missing_ap_metadata_is_handled_in_status_and_snapshot():
    w = ApWorld({"Home": [Bss("", None, "", "", None)]}, idle=True)
    s, _ = make(w)
    s._last_sweep = w.t + s.cfg.sweep_interval_s
    s.tick()
    status = s.snapshot()["status"]
    assert status["state"] == "good"
    assert "bssid" not in status
    assert "channel" not in status and "band" not in status
    assert w.calls == []


class StopDuringProbeWorld(World):
    def __init__(self, quality, on="Home"):
        super().__init__(quality, on)
        self.scheduler = None
        self.stop_on_probe = False

    def probe(self, speed_test=False):
        result = super().probe(speed_test)
        if self.scheduler is not None and self.stop_on_probe:
            self.scheduler.stop()
        return result


def test_stop_during_probe_does_not_initiate_switch_or_record_result():
    w = StopDuringProbeWorld({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, statuses = make(w, bad_checks_in_row=1, cooldown_s=0)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    w.scheduler, w.stop_on_probe = s, True
    s.tick()
    assert w.calls == []
    assert s.last_switch is None and s._pending_return is None
    assert len(s.history.recent("Home")) == 0
    assert s.history.recent_switches() == []
    assert statuses == []


class StopDuringConnectWorld(World):
    def __init__(self, quality, on="Home"):
        super().__init__(quality, on)
        self.scheduler = None
        self.stop_on_connect: str | None = None

    def connect(self, profile, interface, timeout=20.0, bssid=None):
        if profile == self.stop_on_connect and self.scheduler is not None:
            self.calls.append(profile)
            self.timeouts.append(timeout)
            self.scheduler.stop()
            return False
        return super().connect(profile, interface, timeout, bssid)


def test_stop_during_switch_connect_records_no_failure_and_defers_return():
    w = StopDuringConnectWorld({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, statuses = make(w, bad_checks_in_row=1, cooldown_s=0)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    w.scheduler, w.stop_on_connect = s, "Office"
    s.tick()
    assert w.calls == ["Office"] and w.on == "Home"
    assert [r.ok for r in s.history.recent("Office")] == [True]
    assert s.engine._failed_until == {} and s.last_switch is None
    assert "interrupted" in statuses[-1]["note"]
    assert s._pending_return == {"from": "Office", "to": "Home"}
    s._cleanup_on_exit()
    assert s._pending_return is None and w.calls == ["Office"]


class StopDuringVerifyWorld(World):
    def __init__(self, quality, on="Home"):
        super().__init__(quality, on)
        self.scheduler = None
        self.stop_on_verify = False

    def probe(self, speed_test=False):
        result = super().probe(speed_test)
        if (self.scheduler is not None and self.stop_on_verify and self.on == "Office"
                and speed_test):
            self.scheduler.stop()
        return result


def test_stop_during_switch_verification_defers_return_and_cleanup_restores_origin():
    w = StopDuringVerifyWorld({"Home": BAD, "Office": GOOD})
    w.idle = True
    s, statuses = make(w, bad_checks_in_row=1, cooldown_s=0)
    s.history.add("Office", "bb", ProbeResult(w.t - 10, True, *GOOD, False))
    w.scheduler, w.stop_on_verify = s, True
    s.tick()
    assert w.on == "Office" and w.calls == ["Office"]
    assert [r.ok for r in s.history.recent("Office")] == [True]  # verification result skipped
    assert s.last_switch is None and s.history.recent_switches() == []
    assert s.engine.last_switch is None
    assert "interrupted" in statuses[-1]["note"]
    assert s._pending_return == {"from": "Office", "to": "Home"}
    s._cleanup_on_exit()
    assert w.on == "Home" and w.calls == ["Office", "Home"]
    assert s._pending_return is None


def test_stop_during_sweep_connect_records_no_spurious_failure():
    w = StopDuringConnectWorld({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    w.idle = True
    s, statuses = make(w)
    w.scheduler, w.stop_on_connect = s, "Office"
    s.tick()
    assert w.calls == ["Office"] and w.on == "Home"
    assert s.history.recent("Office") == [] and s.history.recent("Cafe") == []
    assert s.history.recent_switches() == [] and s._pending_return is None
    assert "interrupted" in statuses[-1]["note"]


class StopDuringSweepProbeWorld(StopDuringVerifyWorld):
    def probe(self, speed_test=False):
        result = super().probe(speed_test)
        if (self.scheduler is not None and self.stop_on_verify and self.on == "Office"
                and speed_test):
            return ProbeResult.failed("interrupted", self.t)
        return result


def test_stop_during_sweep_probe_skips_failed_history_and_cleanup_restores_origin():
    w = StopDuringSweepProbeWorld({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    w.idle = True
    s, statuses = make(w)
    w.scheduler, w.stop_on_verify = s, True
    s.tick()
    assert w.calls == ["Office"] and w.on == "Office"
    assert s.history.recent("Office") == []  # aborted verification was not recorded as failure
    assert s.history.recent_switches() == [] and s.engine.last_switch is None
    assert "interrupted" in statuses[-1]["note"]
    assert s._pending_return == {"from": "Office", "to": "Home"}
    s._cleanup_on_exit()
    assert w.on == "Home" and w.calls == ["Office", "Home"]
    assert s._pending_return is None


class StopDuringEmergencySweepWorld(StopDuringVerifyWorld):
    def __init__(self, quality, on="Home"):
        super().__init__(quality, on)
        self.visible_after_stop = 0

    def visible_networks(self, interface=None):
        if self.scheduler is not None and self.scheduler._stopping.is_set():
            self.visible_after_stop += 1
        return super().visible_networks(interface)


def test_stop_during_emergency_sweep_defers_return_without_post_stop_network_reads():
    w = StopDuringEmergencySweepWorld({"Home": GOOD, "Office": GOOD, "Cafe": GOOD})
    w.fail_probe = {"Home"}
    w.idle = False
    s, statuses = make(w)
    w.scheduler, w.stop_on_verify = s, True
    s.tick()
    assert w.calls == ["Office"] and w.on == "Office"
    assert w.visible_after_stop == 0  # no fast-path stale check after shutdown
    assert s.history.recent("Office") == []
    assert s.history.recent_switches() == [] and s.engine.last_switch is None
    assert "interrupted" in statuses[-1]["note"]
    assert s._pending_return == {"from": "Office", "to": "Home"}
    s._cleanup_on_exit()
    assert w.on == "Home" and s._pending_return is None


class InterfaceProfilesWorld(World):
    def __init__(self):
        super().__init__({"Home": GOOD})
        self.profile_calls: list[str | None] = []

    def profiles(self, interface=None):
        self.profile_calls.append(interface)
        label = interface or "default"
        return [Profile(f"P-{label}", f"S-{label}", ("WPA2-Personal",))]


def test_profile_cache_tracks_adapter_interface():
    w = InterfaceProfilesWorld()
    s, _ = make(w)
    assert [p.name for p in s._get_profiles("Wi-Fi")] == ["P-Wi-Fi"]
    w.t += 1
    assert [p.name for p in s._get_profiles("Wi-Fi")] == ["P-Wi-Fi"]
    assert w.profile_calls == ["Wi-Fi"]
    assert [p.name for p in s._get_profiles("Wi-Fi 2")] == ["P-Wi-Fi 2"]
    w.t += 1
    assert [p.name for p in s._get_profiles("Wi-Fi 2")] == ["P-Wi-Fi 2"]
    assert w.profile_calls == ["Wi-Fi", "Wi-Fi 2"]
    w.t += s.PROFILE_REFRESH_S + 1
    s._get_profiles("Wi-Fi 2")
    assert w.profile_calls == ["Wi-Fi", "Wi-Fi 2", "Wi-Fi 2"]


def test_profiles_command_replies_through_scheduler_queue():
    w = World({"Home": GOOD, "Office": GOOD})
    s, _ = make(w)
    seen = {}
    s.submit_command("profiles", refresh=True,
                     reply=lambda profiles=None, error=None: seen.update(profiles=profiles, error=error))
    s._process_commands()
    assert seen["error"] is None and [p.name for p in seen["profiles"]] == ["Home", "Office"]

    class BrokenProfiles(World):
        def profiles(self, interface=None):
            raise WlanError("WLAN service unavailable")

    broken, _ = make(BrokenProfiles({"Home": GOOD}))
    failed = {}
    broken._cmd_profiles(refresh=True,
                         reply=lambda profiles=None, error=None: failed.update(error=error))
    assert isinstance(failed["error"], WlanError)


def test_switch_targets_safe_ap_when_same_ssid_has_weaker_ap():
    w = ApWorld({
        "Home": [Bss("h1", 80, auth="WPA2-Personal")],
        "Office": [Bss("rogue", 99, auth="Open"), Bss("safe", 70, auth="WPA2-Personal")],
    }, quality={"Home": BAD, "Office": GOOD}, on="Home", on_bssid="h1", idle=True)
    s, statuses = make(w, cooldown_s=0)
    for _ in range(5):
        w.t += 45
        s.tick()
        if w.on == "Office":
            break
    assert w.on == "Office" and w.on_bssid == "safe"
    assert ("Office", "safe") in w.bssid_calls
    assert ("Office", "rogue") not in w.bssid_calls


def test_scheduler_rejects_network_when_all_aps_have_weaker_security():
    w = ApWorld({
        "Home": [Bss("h1", 80, auth="WPA2-Personal")],
        "Office": [Bss("rogue", 99, auth="Open"), Bss("weak", 70, auth="WPA-Personal")],
    }, quality={"Home": BAD, "Office": GOOD}, on="Home", on_bssid="h1", idle=True)
    s, statuses = make(w, cooldown_s=0)
    for _ in range(6):
        w.t += 45
        s.tick()
    assert w.on == "Home" and w.bssid_calls == [] and "Office" not in w.calls
    rows = {row["profile"]: row for row in s.snapshot()["decision"]["candidates"]}
    assert "differs" in rows["Office"]["status"]


def test_confirm_targets_safe_ap_when_same_ssid_has_weaker_ap():
    w = ApWorld({
        "Home": [Bss("h1", 80, auth="WPA2-Personal")],
        "Office": [Bss("rogue", 99, auth="Open"), Bss("safe", 70, auth="WPA2-Personal")],
    }, quality={"Home": BAD, "Office": GOOD}, on="Home", on_bssid="h1", idle=True)
    s, statuses = make(w, mode="confirm", bad_checks_in_row=3, cooldown_s=0)
    s.history.add("Office", "safe", ProbeResult(w.t - 10, True, *GOOD, False))
    for _ in range(3):
        w.t += 45
        s.tick()
    assert w.on == "Home" and w.bssid_calls == []
    assert s.snapshot()["recommendation"]["profile"] == "Office"
    s._cmd_confirm()
    assert w.on == "Office" and w.on_bssid == "safe"
    assert w.bssid_calls == [("Office", "safe")]


def test_scheduler_warns_about_weaker_same_ssid_ap():
    w = ApWorld({
        "Home": [Bss("h1", 80, auth="WPA2-Personal"), Bss("evil", 95, auth="Open")],
    }, quality={"Home": GOOD}, on="Home", on_bssid="h1", idle=True)
    s, statuses = make(w)
    warnings = []
    s._on_warning = warnings.append
    s.tick()
    assert any("evil" in msg and "fake copy" in msg for msg in warnings)
