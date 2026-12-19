"""Light probe loop and idle-time sweeps."""
from __future__ import annotations

import logging
import threading
import time

from .config import Config
from .decision import (Candidate, DecisionEngine, evil_twin_warnings, ineligible_reason,
                       switch_and_verify)
from .history import History
from .log import decision_log
from .probe import ProbeResult, probe
from .scoring import network_score, recent_score, sample_quality
from .steering import steer_target
from .wlan import CurrentConnection, Profile, VisibleNetwork, WlanError, find_bss

log = logging.getLogger("wifipicker.scheduler")


class Scheduler(threading.Thread):
    PROFILE_REFRESH_S = 600
    RECOVER_RETRY_S = 5.0
    CLEANUP_TIMEOUT_S = 8.0
    FAST_PROBE_INTERVAL_S = 5.0
    SETTLE_GRACE_S = 8.0
    SETTLE_RECHECK_S = 3.0

    def __init__(self, cfg: Config, wlan, history: History, engine: DecisionEngine, idle,
                 probe_fn=None, on_status=None, on_warning=None, on_switch=None, clock=time.time,
                 conditions=None):
        super().__init__(name="wifipicker-scheduler", daemon=True)
        self.cfg, self.wlan, self.history, self.engine, self.idle = cfg, wlan, history, engine, idle
        self.conditions = conditions
        self.probe_fn = probe_fn or (lambda speed_test=False: probe(speed_test=speed_test))
        self._on_status = on_status or (lambda s: None)
        self._on_warning = on_warning or (lambda m: None)
        self._on_switch = on_switch or (lambda e: None)
        self.clock = clock
        self._pause: str | None = None
        self._undo_requested = False
        self.last_switch: dict | None = None
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._force = False
        self._ticks = 0
        self._last_sweep = 0.0
        self._pending_return: dict | None = None
        self._profiles: list[Profile] = []
        self._profiles_at: float | None = None
        self._warned: set[str] = set()
        self._next_delay = cfg.probe_interval_s
        self._profile_seen: str | None = None
        self._settle_until = 0.0
        self._manual_until = 0.0
        self._steer_pair: tuple[str, str] | None = None
        self._steer_streak = 0
        self._steer_cooldown_until = 0.0
        self._steer_benched_until: dict[str, float] = {}

    # control -------------------------------------------------------------
    def _recover_wlan(self) -> None:
        recover = getattr(self.wlan, "recover", None)
        if recover is None:
            return
        try:
            recover()
        except Exception:
            log.warning("Wi-Fi backend recovery failed", exc_info=True)

    def _cleanup_on_exit(self) -> None:
        """Restore the origin network if a sweep was interrupted and we are still on its test network."""
        pending, self._pending_return = self._pending_return, None
        if pending is None:
            return
        try:
            cur = self.wlan.current()
            if cur is None or not cur.connected or cur.profile != pending["from"]:
                return
            decision_log.info("quit while return pending: reconnecting to %s", pending["to"])
            ok = self.wlan.connect(pending["to"], cur.interface, timeout=self.CLEANUP_TIMEOUT_S)
        except WlanError as exc:
            log.warning("quit cleanup: could not return to %s: %s", pending["to"], exc)
            return
        if not ok:
            log.warning("quit cleanup: could not return to %s", pending["to"])

    def run(self) -> None:
        log.info("scheduler started")
        try:
            while not self._stopping.is_set():
                self._wake.clear()
                if self._undo_requested:
                    self._undo_requested = False
                    try:
                        self.undo()
                    except Exception:
                        log.exception("undo failed")
                forced, self._force = self._force, False
                if forced:
                    self._invalidate_conditions()
                if not self.cfg.paused or forced:
                    try:
                        self.tick(allow_actions=not self.cfg.paused)
                    except WlanError as exc:
                        log.warning("Wi-Fi backend error: %s", exc)
                        self._emit({"state": "error", "note": "Wi-Fi backend error, retrying"})
                        self._recover_wlan()
                        delay = self.RECOVER_RETRY_S
                    except Exception:
                        log.exception("check failed")
                        self._emit({"state": "error", "note": "Check failed, see log"})
                        delay = self.cfg.probe_interval_s
                    else:
                        delay = self._next_delay
                else:
                    self._emit({"state": "paused", "note": "Paused"})
                    delay = self.cfg.probe_interval_s
                self._wake.wait(delay)
        finally:
            try:
                self._cleanup_on_exit()
            except Exception:
                log.exception("quit cleanup failed")

    def check_now(self) -> None:
        self._force = True
        self._wake.set()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()

    def request_undo(self) -> None:
        """Ask the scheduler thread to undo the last switch (keeps all Wi-Fi calls on one thread)."""
        self._undo_requested = True
        self._force = True
        self._wake.set()

    def undo_available(self) -> bool:
        return self.last_switch is not None and self.clock() - self.last_switch["ts"] <= self.cfg.undo_window_s

    def undo(self) -> bool:
        event, self.last_switch = self.last_switch, None
        if event is None or self.clock() - event["ts"] > self.cfg.undo_window_s:
            self._emit({"state": "good", "note": "Nothing to undo"})
            return False
        cur = self.wlan.current()
        if cur is None or not cur.connected or cur.profile != event["to"]:
            decision_log.info("undo skipped: no longer on %s", event["to"])
            self._emit({"state": "good", "note": f"Not undone: no longer on {event['to']}"})
            return False
        ok = self._connect(event["from"], cur.interface)
        self.engine.note_switch()
        if ok:
            self._start_manual_grace()
        else:
            self._resync_profile_seen(cur.interface)
        decision_log.info("undo: back to %s %s", event["from"], "ok" if ok else "FAILED")
        self._emit({"state": "good" if ok else "error",
                    "note": f"Undone: back on {event['from']}" if ok else f"Could not rejoin {event['from']}"})
        return ok

    def _record_switch(self, old: str, new: str, old_score: float, new_quality: float | None, why: str) -> None:
        self.last_switch = {"from": old, "to": new, "old_score": round(old_score),
                            "new_quality": None if new_quality is None else round(new_quality),
                            "why": why, "ts": self.clock()}
        self._manual_until = 0.0
        self._on_switch(dict(self.last_switch))

    def profiles(self, refresh: bool = False) -> list[Profile]:
        return self._get_profiles(None, refresh)

    # helpers -------------------------------------------------------------
    def _emit(self, status: dict) -> None:
        status.setdefault("ts", self.clock())
        self._on_status(status)

    def _invalidate_conditions(self) -> None:
        invalidate = getattr(self.conditions, "invalidate", None)
        if invalidate is not None:
            invalidate()

    def _probe(self, speed_test: bool = False):
        """Probe through one place so paused work (speed tests) is downgraded consistently."""
        return self.probe_fn(speed_test=bool(speed_test) and self._pause is None)

    def _update_pause(self, cur: CurrentConnection) -> None:
        if self.conditions is None:
            self._pause = None
            return
        key = f"{cur.interface}|{cur.profile}|{cur.bssid}"
        self._pause = self.conditions.pause_reason(self.clock(), key)

    def _connect(self, profile: str, interface: str, timeout: float = 20.0,
                 bssid: str | None = None) -> bool:
        """Join through one place so app-initiated connections arm the settle window."""
        if bssid is None:
            ok = self.wlan.connect(profile, interface, timeout=timeout)
        else:
            ok = self.wlan.connect(profile, interface, timeout=timeout, bssid=bssid)
        if ok:
            self._profile_seen = profile
            self._settle_until = self.clock() + self.SETTLE_GRACE_S
        return ok

    @staticmethod
    def _ap_status(cur: CurrentConnection, visible: list[VisibleNetwork] | None = None) -> dict:
        info: dict = {}
        if cur.bssid:
            info["bssid"] = cur.bssid
        if cur.rx_rate_mbps is not None:
            info["rx_rate_mbps"] = cur.rx_rate_mbps
        if cur.tx_rate_mbps is not None:
            info["tx_rate_mbps"] = cur.tx_rate_mbps
        if visible is not None:
            bss = find_bss(cur.bssid, visible)
            if bss is not None:
                if bss.band:
                    info["band"] = bss.band
                if bss.channel:
                    info["channel"] = bss.channel
                if bss.rssi_dbm is not None:
                    info["rssi_dbm"] = bss.rssi_dbm
        return info

    def _reset_steer(self) -> None:
        self._steer_pair = None
        self._steer_streak = 0

    def _try_steer(self, cur: CurrentConnection, visible: list[VisibleNetwork], iface: str,
                   now: float, in_grace: bool, status: dict) -> bool:
        """Reconnect to a stronger access point of the same SSID once it has been stronger in a row."""
        if not getattr(self.wlan, "supports_bssid", False):
            self._reset_steer()
            return False
        self._steer_benched_until = {bssid: until for bssid, until in self._steer_benched_until.items()
                                     if until > now}
        target = steer_target(cur, visible, self.cfg, exclude=self._steer_benched_until)
        if target is None:
            self._reset_steer()
            return False
        pair = ((cur.bssid or "").strip().lower(), target.bssid)
        if pair == self._steer_pair:
            self._steer_streak += 1
        else:
            self._steer_pair, self._steer_streak = pair, 1
        if self._steer_streak < max(1, self.cfg.steer_checks_in_row):
            return False
        if now < self._steer_cooldown_until:
            return False
        hold = None if self.idle.is_idle() else (self.idle.busy_reason() or "system busy")
        if hold is None and in_grace:
            hold = "manual network choice"
        if hold:
            status["note"] = f"Stronger access point found, steer held: {hold}"
            return False
        self._reset_steer()
        self._steer_cooldown_until = now + self.cfg.steer_cooldown_s
        old_signal = cur.signal
        decision_log.info("steer %s AP %s -> %s (signal %s%% -> %s%%)", cur.profile, cur.bssid,
                          target.bssid, old_signal, target.signal)
        ok = self._connect(cur.profile, iface, bssid=target.bssid)
        after = self.wlan.current(iface) if ok else None
        if not ok or after is None or not after.connected or after.bssid.lower() != target.bssid:
            self._steer_benched_until[target.bssid] = now + self.cfg.steer_cooldown_s
            status["note"] = (f"Could not steer to a stronger access point "
                              f"(signal {old_signal}% → {target.signal}%)")
            return False
        status["note"] = f"Steered to a stronger access point (signal {old_signal}% → {target.signal}%)"
        for key in ("bssid", "band", "channel", "rssi_dbm", "rx_rate_mbps", "tx_rate_mbps"):
            status.pop(key, None)
        status.update(self._ap_status(after, visible))
        if target.band:
            status["band"] = target.band
        if target.channel:
            status["channel"] = target.channel
        return True

    def _resync_profile_seen(self, interface: str) -> None:
        cur = self.wlan.current(interface)
        self._profile_seen = cur.profile if cur is not None and cur.connected and cur.profile else None

    def _start_manual_grace(self, now: float | None = None) -> None:
        now = self.clock() if now is None else now
        self._manual_until = now + self.cfg.manual_grace_s
        self._settle_until = now + self.SETTLE_GRACE_S

    def _in_manual_grace(self, now: float) -> bool:
        return now < self._manual_until

    def _detect_manual_change(self, cur: CurrentConnection, now: float) -> None:
        if self._profile_seen is None:
            self._profile_seen = cur.profile
            return
        if cur.profile == self._profile_seen:
            return
        previous, self._profile_seen = self._profile_seen, cur.profile
        self._start_manual_grace(now)
        grace = f"for {self.cfg.manual_grace_s}s" if self.cfg.manual_grace_s > 0 else "(grace disabled)"
        decision_log.info("network changed to %s (was %s); respecting manual choice %s",
                          cur.profile, previous, grace)

    def _stale_candidates(self, origin: str, profiles: list[Profile], iface: str) -> list[Candidate]:
        pool = self._candidates(profiles, self.wlan.visible_networks(iface), exclude=origin)
        stale = [c for c in pool if self._is_stale(c.profile.name)]
        return sorted(stale, key=lambda c: c.network.signal or 0, reverse=True)

    def _get_profiles(self, interface: str | None, refresh: bool = False) -> list[Profile]:
        now = self.clock()
        if refresh or self._profiles_at is None or now - self._profiles_at > self.PROFILE_REFRESH_S:
            try:
                self._profiles = self.wlan.profiles(interface)
                self._profiles_at = now
            except WlanError:
                log.warning("could not read saved profiles", exc_info=True)
        return self._profiles

    def _score(self, name: str, signal: int | None) -> float | None:
        now = self.clock()
        since = now - self.cfg.history_keep_days * 86400
        return network_score(self.history.recent(name, since), signal, now, self.cfg.history_half_life_s)

    def _is_stale(self, name: str) -> bool:
        last = self.history.last(name)
        if last is None:
            return True
        age = self.clock() - last.ts
        if age >= self.cfg.stale_after_s:
            return True
        # A failed attempt (join failure, captive portal, outage) is retried on the next idle
        # sweep rather than being treated as good for stale_after_s hours.
        return not last.ok and age >= min(self.cfg.stale_after_s, self.cfg.sweep_interval_s)

    def _candidates(self, profiles: list[Profile], visible: list[VisibleNetwork], exclude: str) -> list[Candidate]:
        by_ssid: dict[str, list[VisibleNetwork]] = {}
        for n in visible:
            by_ssid.setdefault(n.ssid, []).append(n)
        result = []
        for p in profiles:
            if p.name == exclude:
                continue
            nets = by_ssid.get(p.ssid, [])
            if ineligible_reason(p, nets, self.cfg):
                continue
            best_net = max(nets, key=lambda n: n.signal or 0)
            result.append(Candidate(p, best_net, self._score(p.name, best_net.signal)))
        return result

    def _warn_evil_twins(self, profiles, visible) -> None:
        for msg in evil_twin_warnings(profiles, visible):
            if msg not in self._warned:
                self._warned.add(msg)
                decision_log.warning(msg)
                self._on_warning(msg)

    # main work -----------------------------------------------------------
    def _handle_pending_return(self, cur: CurrentConnection) -> CurrentConnection:
        """Restore the original network after an interrupted sweep, once switching is safe again."""
        pending = self._pending_return
        if pending is None:
            return cur
        if cur.profile != pending["from"]:
            self._pending_return = None
            return cur
        if self.idle.switch_block_reason():
            return cur
        self._pending_return = None
        decision_log.info("idle sweep: returning to %s", pending["to"])
        if not self._connect(pending["to"], cur.interface):
            decision_log.warning("idle sweep: could not return to %s", pending["to"])
            return cur
        return self.wlan.current(cur.interface) or cur

    def tick(self, allow_actions: bool = True) -> None:
        self._next_delay = self.cfg.probe_interval_s
        cur = self.wlan.current()
        if cur is None:
            return self._emit({"state": "disconnected", "note": "No Wi-Fi adapter found"})
        self.idle.set_interface(cur.interface)
        self.idle.sample()
        if not cur.connected or not cur.profile:
            return self._emit({"state": "disconnected", "note": "Wi-Fi is not connected"})
        if allow_actions:
            cur = self._handle_pending_return(cur)

        self._detect_manual_change(cur, self.clock())
        self._update_pause(cur)

        iface = cur.interface
        self._ticks += 1
        speed = (self._ticks - 1) % max(1, self.cfg.speed_test_every) == 0
        result = self._probe(speed_test=speed)
        now = self.clock()
        quality = sample_quality(result)

        if not result.ok and now < self._settle_until:
            status = {
                "state": "settling",
                "ssid": cur.ssid, "profile": cur.profile, "signal": cur.signal,
                "quality": round(quality), "score": round(recent_score(quality, cur.signal)),
                "latency_ms": result.latency_ms, "loss": result.loss, "captive": result.captive,
                "note": "Waiting for the connection to settle",
            }
            status.update(self._ap_status(cur))
            self._next_delay = self.SETTLE_RECHECK_S
            return self._emit(status)

        self.history.add(cur.profile, cur.bssid, result)
        self.engine.record_quality(quality)

        profiles = self._get_profiles(iface)
        visible = self.wlan.visible_networks(iface)
        self._warn_evil_twins(profiles, visible)
        current_score = recent_score(quality, cur.signal)

        status = {
            "state": "good" if quality >= self.cfg.bad_quality else "bad",
            "ssid": cur.ssid, "profile": cur.profile, "signal": cur.signal,
            "quality": round(quality), "score": round(current_score),
            "latency_ms": result.latency_ms, "loss": result.loss, "captive": result.captive,
        }
        status.update(self._ap_status(cur, visible))
        log.debug("probe %s quality=%.0f score=%.0f %s", cur.profile, quality, current_score, result)
        if not allow_actions:
            self._reset_steer()
            status.update(state="paused", note="Paused (checked only)")
            return self._emit(status)

        emergency = not result.ok
        in_grace = self._in_manual_grace(now)
        block = self.idle.switch_block_reason()
        candidates = self._candidates(profiles, visible, exclude=cur.profile)
        decision = self.engine.evaluate(cur.profile, current_score, candidates, emergency=emergency)
        status["note"] = decision.reason
        moved = False
        swept = False
        attempt_failed = False
        if decision.switch and decision.target:
            if emergency:
                if block:
                    status["note"] = f"Connection is down, switch held: {block}"
                else:
                    outcome = switch_and_verify(
                        self.wlan, iface, cur.profile, decision.target.profile.name, current_score,
                        self._probe, self.history, self.engine, connect=self._connect)
                    status["note"] = outcome.reason
                    attempt_failed = not outcome.switched
                    if outcome.switched:
                        self._record_switch(cur.profile, decision.target.profile.name, current_score,
                                            outcome.new_quality, "connection was down")
                        moved = True
                    self._resync_profile_seen(iface)
            else:
                hold = None if self.idle.is_idle() else (self.idle.busy_reason() or "system busy")
                if hold is None and in_grace:
                    hold = "manual network choice"
                if hold:
                    status["note"] = f"Better network found, switch held: {hold}"
                else:
                    outcome = switch_and_verify(
                        self.wlan, iface, cur.profile, decision.target.profile.name, current_score,
                        self._probe, self.history, self.engine, connect=self._connect)
                    status["note"] = outcome.reason
                    attempt_failed = not outcome.switched
                    if outcome.switched:
                        self._record_switch(cur.profile, decision.target.profile.name, current_score,
                                            outcome.new_quality, "connection was bad")
                        moved = True
                    self._resync_profile_seen(iface)
        elif emergency and not block and self._stale_candidates(cur.profile, profiles, iface):
            note, moved = self._sweep(cur.profile, current_score, profiles, iface, emergency=True)
            swept = True
            if note:
                status["note"] = note
        elif now - self._last_sweep >= self.cfg.sweep_interval_s and not in_grace and self.idle.is_idle():
            if self._pause:
                if not emergency:
                    status["note"] = f"{status['note']}; idle testing paused: {self._pause}"
            else:
                note, moved = self._sweep(cur.profile, current_score, profiles, iface)
                swept = bool(note) or moved
                if note:
                    status["note"] = note

        if not emergency and not decision.switch and not moved and not swept and not attempt_failed:
            self._try_steer(cur, visible, iface, now, in_grace, status)
        else:
            self._reset_steer()

        fast = False
        if emergency and not moved:
            ready_positive = any(c.score > 0 for c in self.engine.ready_candidates(cur.profile, candidates))
            fast = ready_positive or bool(self._stale_candidates(cur.profile, profiles, iface))
        elif not moved:
            if attempt_failed:
                required = self.engine.required_score(current_score)
                ready = self.engine.ready_candidates(cur.profile, candidates)
                fast = any(c.score >= required for c in ready)
            elif (quality < self.cfg.bad_quality and not in_grace and self.idle.is_idle()
                  and self.engine.bad_streak < self.cfg.bad_checks_in_row):
                fast = True
        if fast:
            self._next_delay = self.FAST_PROBE_INTERVAL_S
        self._emit(status)

    def _sweep(self, origin: str, origin_score: float, profiles: list[Profile], iface: str,
               emergency: bool = False) -> tuple[str, bool]:
        """While idle (or in an emergency), test stale networks, then stay on the best one."""
        self._last_sweep = self.clock()
        stale = self._stale_candidates(origin, profiles, iface)[: self.cfg.max_tests_per_sweep]
        if not stale:
            return "", False
        tested = []
        interrupted = False
        for c in stale:
            blocked = self.idle.switch_block_reason() is not None if emergency else not self.idle.is_idle()
            if self._stopping.is_set() or self.cfg.paused or blocked:
                interrupted = True
                break
            name = c.profile.name
            decision_log.info("%s sweep: testing %s", "emergency" if emergency else "idle", name)
            if not self._connect(name, iface):
                self.history.add(name, "", ProbeResult.failed("connect failed"))
                continue
            now_on = self.wlan.current(iface)
            self.history.add(name, now_on.bssid if now_on else "", self._probe(speed_test=True))
            tested.append(name)

        if interrupted:
            on = self.wlan.current(iface)
            return self._abort_sweep(origin, on.profile if on and on.connected else "", iface, emergency), False

        scored = [c for c in self._candidates(profiles, self.wlan.visible_networks(iface), exclude=origin)
                  if c.score is not None]
        best = max(scored, key=lambda c: c.score, default=None)
        on = self.wlan.current(iface)
        on_name = on.profile if on and on.connected else ""
        accepted = best is not None and (best.score > 0 if emergency
                                         else best.score >= self.engine.required_score(origin_score))
        if accepted:
            if on_name == best.profile.name or self._connect(best.profile.name, iface):
                self.engine.note_switch()
                label = "Emergency test" if emergency else "Idle test"
                decision_log.info("%s: staying on %s (%.0f vs %.0f)", label.lower(), best.profile.name,
                                  best.score, origin_score)
                self._record_switch(origin, best.profile.name, origin_score, best.score,
                                    "emergency test found working network" if emergency
                                    else "idle test found better")
                return f"{label}: moved to {best.profile.name}", True
        if on_name != origin and not self._connect(origin, iface):
            decision_log.warning("%s sweep: could not return to %s",
                                 "emergency" if emergency else "idle", origin)
        if tested:
            label = "Emergency test" if emergency else "Idle test"
            return f"{label}: checked {', '.join(tested)}; staying on {origin}", False
        return "", False

    def _abort_sweep(self, origin: str, on_name: str, iface: str, emergency: bool = False) -> str:
        """Never move to a better network after an interruption; return to the origin network."""
        label = "Emergency test" if emergency else "Idle test"
        if on_name == origin:
            return f"{label} interrupted; staying on {origin}"
        if self.idle.switch_block_reason():
            self._pending_return = {"from": on_name, "to": origin}
            decision_log.info("%s sweep interrupted; will return to %s once clear",
                              "emergency" if emergency else "idle", origin)
            return f"{label} interrupted; will return to {origin}"
        if not self._connect(origin, iface):
            decision_log.warning("%s sweep: could not return to %s",
                                 "emergency" if emergency else "idle", origin)
            return f"{label} interrupted; could not return to {origin}"
        return f"{label} interrupted; back on {origin}"
