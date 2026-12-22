"""Light probe loop and idle-time sweeps."""
from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import asdict

from .config import MODES, Config
from .decision import (Candidate, DecisionEngine, evil_twin_warnings, ineligible_reason,
                       security_mismatch, switch_and_verify, visible_signal)
from .history import History
from .log import decision_log
from .probe import ProbeResult, invoke_probe, probe
from .scoring import network_score, recent_score, sample_quality
from .steering import channel_congestion, steer_target
from .wlan import (Bss, CurrentConnection, Profile, VisibleNetwork, WlanError, bss_security_problem,
                   find_bss, is_secure_auth)

log = logging.getLogger("wifipicker.scheduler")


class Scheduler(threading.Thread):
    PROFILE_REFRESH_S = 600
    RECOVER_RETRY_S = 5.0
    CLEANUP_TIMEOUT_S = 8.0
    FAST_PROBE_INTERVAL_S = 5.0
    SETTLE_GRACE_S = 8.0
    SETTLE_RECHECK_S = 3.0
    HISTORY_PRUNE_INTERVAL_S = 3600.0
    STEER_EVIDENCE_MAX_AGE_S = 3600.0

    def __init__(self, cfg: Config, wlan, history: History, engine: DecisionEngine, idle,
                 probe_fn=None, on_status=None, on_warning=None, on_switch=None, clock=time.time,
                 conditions=None, on_snapshot=None, on_config_change=None):
        super().__init__(name="wifipicker-scheduler", daemon=True)
        self.cfg, self.wlan, self.history, self.engine, self.idle = cfg, wlan, history, engine, idle
        self.conditions = conditions
        self.probe_fn = probe_fn or probe
        self._on_status = on_status or (lambda s: None)
        self._on_warning = on_warning or (lambda m: None)
        self._on_switch = on_switch or (lambda e: None)
        self._on_snapshot = on_snapshot or (lambda s: None)
        self.on_config_change = on_config_change
        self.clock = clock
        self._pause: str | None = None
        self.last_switch: dict | None = None
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._cleaning_up = False
        self._force = False
        self._active_interface: str | None = None
        bind_stop = getattr(self.wlan, "bind_stop_checker", None)
        if callable(bind_stop):
            # Lets long connection waits abort promptly without changing the backend API
            # used by tests and the netsh fallback, while cleanup can still restore.
            try:
                bind_stop(lambda: self._stopping.is_set() and not self._cleaning_up)
            except Exception:
                log.debug("could not bind backend stop checker", exc_info=True)
        self._ticks = 0
        self._last_sweep = 0.0
        self._pending_return: dict | None = None
        self._return_hold_note: str | None = None
        self._profiles: list[Profile] = []
        self._profiles_at: float | None = None
        self._profiles_interface: str | None = None
        self._warned: set[str] = set()
        self._next_delay = cfg.probe_interval_s
        self._profile_seen: str | None = None
        self._settle_until = 0.0
        self._manual_until = 0.0
        self._steer_pair: tuple[str, str] | None = None
        self._steer_streak = 0
        self._steer_cooldown_until = 0.0
        self._steer_benched_until: dict[str, float] = {}
        self._state_lock = threading.RLock()
        self._commands: queue.Queue[tuple[str, dict]] = queue.Queue()
        self._temp_pause_until: float | None = None
        self._last_status: dict = {}
        self._last_visible: list[VisibleNetwork] = []
        self._last_profiles: list[Profile] = []
        self._last_decision: dict = {}
        self._recommendation: dict | None = None
        self._recommendation_seq = 0
        self._last_history_prune: float | None = None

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
        with self._state_lock:
            pending, self._pending_return = self._pending_return, None
        if pending is None:
            return
        self._cleaning_up = True
        try:
            cur = self._current()
            if cur is None or not cur.connected or cur.profile != pending["from"]:
                return
            decision_log.info("quit while return pending: reconnecting to %s", pending["to"])
            ok = self.wlan.connect(pending["to"], cur.interface, timeout=self.CLEANUP_TIMEOUT_S)
            if not ok:
                log.warning("quit cleanup: could not return to %s", pending["to"])
        except WlanError as exc:
            log.warning("quit cleanup: could not return to %s: %s", pending["to"], exc)
        finally:
            self._cleaning_up = False

    @staticmethod
    def _noop(*_args, **_kwargs) -> None:
        return None

    def run(self) -> None:
        log.info("scheduler started")
        try:
            while not self._stopping.is_set():
                self._wake.clear()
                try:
                    self._process_commands()
                except Exception:
                    log.exception("scheduler command failed")
                if self._stopping.is_set():
                    break
                forced, self._force = self._force, False
                if forced:
                    self._invalidate_conditions()
                now = self.clock()
                self._expire_temporary_pause(now)
                paused = bool(self.cfg.paused or self._temporary_pause_active(now))
                if not paused or forced:
                    try:
                        self.tick(allow_actions=not paused)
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
                    status = dict(self._last_status)
                    status.pop("temp_pause_until", None)
                    status.update(state="paused", note="Paused" if self.cfg.paused else "Temporarily paused",
                                  ts=now)
                    self._emit(status)
                    delay = self.cfg.probe_interval_s
                    remaining = self._temporary_pause_remaining(now)
                    if remaining is not None:
                        delay = min(delay, max(0.05, remaining))
                self._wake.wait(delay)
        finally:
            try:
                self._cleanup_on_exit()
            except Exception:
                log.exception("quit cleanup failed")

    def check_now(self) -> None:
        """Queue an immediate check; the scheduler thread owns all scheduler state."""
        self.submit_command("check_now")

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()

    def request_undo(self) -> None:
        """Ask the scheduler thread to undo the last switch (keeps all Wi-Fi calls on one thread)."""
        self.submit_command("undo")

    def submit_command(self, name: str, **payload) -> None:
        self._commands.put((str(name), payload))
        self._wake.set()

    def request_connect(self, profile: str, bssid: str | None = None) -> None:
        self.submit_command("connect", profile=profile, bssid=bssid)

    def request_confirm(self, profile: str | None = None) -> None:
        self.submit_command("confirm", profile=profile)

    def request_dismiss_recommendation(self) -> None:
        self.submit_command("dismiss")

    def request_temporary_pause(self, seconds: float) -> None:
        self.submit_command("temp_pause", seconds=seconds)

    def request_set_paused(self, paused: bool) -> None:
        self.submit_command("set_paused", paused=bool(paused))

    def request_set_mode(self, mode: str) -> None:
        self.submit_command("set_mode", mode=str(mode))

    def request_set_pin(self, profile: str | None) -> None:
        self.submit_command("set_pin", profile=str(profile or ""))

    def request_snapshot(self) -> None:
        self.submit_command("snapshot")

    def _process_commands(self) -> None:
        while not self._stopping.is_set():
            try:
                name, payload = self._commands.get_nowait()
            except queue.Empty:
                break
            handler = getattr(self, f"_cmd_{name}", None)
            if handler is None:
                log.warning("unknown scheduler command %r", name)
                continue
            try:
                handler(**payload)
            except WlanError as exc:
                log.warning("command %s failed: %s", name, exc)
                self._emit({"state": "error", "note": f"Wi-Fi error: {exc}"})
            except Exception:
                log.exception("command %s failed", name)
                self._emit({"state": "error", "note": f"Command failed: {name}"})

    def _expire_temporary_pause(self, now: float | None = None) -> None:
        now = self.clock() if now is None else now
        with self._state_lock:
            until = self._temp_pause_until
            if until is not None and now >= until:
                self._temp_pause_until = None

    def _temporary_pause_active(self, now: float | None = None) -> bool:
        now = self.clock() if now is None else now
        with self._state_lock:
            return self._temp_pause_until is not None and now < self._temp_pause_until

    def _temporary_pause_remaining(self, now: float | None = None) -> float | None:
        now = self.clock() if now is None else now
        with self._state_lock:
            until = self._temp_pause_until
        if until is None or now >= until:
            return None
        return until - now

    def set_temporary_pause(self, seconds: float, now: float | None = None) -> None:
        if seconds is None or float(seconds) <= 0:
            with self._state_lock:
                self._temp_pause_until = None
        else:
            now = self.clock() if now is None else now
            with self._state_lock:
                self._temp_pause_until = now + float(seconds)
        self._wake.set()

    def clear_temporary_pause(self) -> None:
        self.set_temporary_pause(0)

    def temporary_pause_until(self) -> float | None:
        with self._state_lock:
            return self._temp_pause_until

    def _cmd_temp_pause(self, seconds=0) -> None:
        self.set_temporary_pause(seconds)
        status = dict(self._last_status)
        until = self.temporary_pause_until()
        status["note"] = "Temporary pause cleared" if until is None else "Temporarily paused"
        if until is not None:
            status["temp_pause_until"] = until
        else:
            status.pop("temp_pause_until", None)
        status["ts"] = self.clock()
        self._emit(status)

    def _config_changed(self) -> None:
        callback = self.on_config_change
        if callback is None:
            return
        try:
            callback()
        except Exception:
            log.warning("could not persist config change", exc_info=True)

    def _cmd_set_paused(self, paused=False) -> None:
        paused = bool(paused)
        changed = self.cfg.paused != paused
        self.cfg.paused = paused
        if paused:
            self.clear_temporary_pause()
        if changed:
            self._config_changed()
        self._force = True
        self._wake.set()
        self._publish_snapshot()

    def _cmd_set_mode(self, mode="automatic") -> None:
        if mode not in MODES:
            log.warning("ignoring unknown operating mode %r", mode)
            return
        changed = self.cfg.mode != mode
        self.cfg.mode = mode
        if mode != "automatic":
            self._reset_steer()
        if changed:
            self._clear_recommendation()
            self._config_changed()
        self._force = True
        self._wake.set()
        self._publish_snapshot()

    def _cmd_set_pin(self, profile="") -> None:
        profile = str(profile or "")
        if len(profile) > 256 or any(ord(ch) < 32 for ch in profile):
            log.warning("ignoring invalid pinned network")
            return
        changed = self.cfg.pinned_network != profile
        self.cfg.pinned_network = profile
        if changed:
            # Any pin change can invalidate a pending recommendation (the target may
            # have become pinned, or the current network may now be protected).
            self._clear_recommendation()
            self._config_changed()
        self._publish_snapshot()

    def _cmd_check_now(self) -> None:
        self._force = True

    def _cmd_undo(self) -> None:
        self.undo()

    def _cmd_snapshot(self) -> None:
        self._publish_snapshot()

    def undo_available(self) -> bool:
        with self._state_lock:
            event = self.last_switch
        return event is not None and self.clock() - event["ts"] <= self.cfg.undo_window_s

    def undo(self) -> bool:
        with self._state_lock:
            event = dict(self.last_switch) if self.last_switch else None
        if event is None or self.clock() - event["ts"] > self.cfg.undo_window_s:
            with self._state_lock:
                self.last_switch = None
            self._emit({"state": "good", "note": "Nothing to undo"})
            return False
        event_interface = event.get("interface") or None
        cur = self._current(event_interface) if event_interface else self._current()
        if cur is None or not cur.connected or cur.profile != event["to"]:
            with self._state_lock:
                self.last_switch = None
            decision_log.info("undo skipped: no longer on %s", event["to"])
            self._emit({"state": "good", "note": f"Not undone: no longer on {event['to']}"})
            return False
        if self._stopping.is_set():
            note = f"Undo interrupted; will return to {event['from']} on quit"
            self._defer_interrupted_return(event["to"], event["from"], cur.interface)
            self._emit({"state": "error", "note": note})
            return False
        ok = self._connect(event["from"], cur.interface)
        if ok:
            # Only consume the undo opportunity after the return connection succeeded.
            with self._state_lock:
                self.last_switch = None
            self.engine.note_switch()
            self._start_manual_grace()
            with self._state_lock:
                self._pending_return = None
            self._clear_recommendation()
            after = self.wlan.current(cur.interface)
            try:
                self.history.add_switch({
                    "ts": self.clock(), "kind": "undo", "from": event["to"], "to": event["from"],
                    "from_bssid": cur.bssid, "to_bssid": after.bssid if after else "",
                    "old_score": event.get("old_score"),
                    "new_quality": None, "why": "undo last switch",
                    "interface": cur.interface,
                })
            except Exception:
                log.warning("could not record undo history", exc_info=True)
        elif self._stopping.is_set():
            self._defer_interrupted_return(event["to"], event["from"], cur.interface)
            decision_log.info("undo interrupted by shutdown; return to %s deferred to quit cleanup",
                              event["from"])
            self._emit({"state": "error",
                        "note": f"Undo interrupted; will return to {event['from']} on quit"})
            return False
        else:
            self._resync_profile_seen(cur.interface)
        decision_log.info("undo: back to %s %s", event["from"], "ok" if ok else "FAILED")
        self._emit({"state": "good" if ok else "error",
                    "note": f"Undone: back on {event['from']}" if ok else f"Could not rejoin {event['from']}"})
        return ok

    def _record_switch(self, old: str, new: str, old_score: float, new_quality: float | None, why: str,
                       *, kind: str = "network", from_bssid: str = "", to_bssid: str = "",
                       interface: str = "") -> None:
        event = {"from": old, "to": new, "old_score": round(old_score),
                 "new_quality": None if new_quality is None else round(new_quality),
                 "why": why, "ts": self.clock(), "kind": kind,
                 "from_bssid": from_bssid, "to_bssid": to_bssid}
        if interface:
            event["interface"] = interface
        with self._state_lock:
            self.last_switch = dict(event)
        self._manual_until = 0.0
        self._clear_recommendation()
        try:
            self.history.add_switch(event)
        except Exception:
            log.warning("could not persist switch history", exc_info=True)
        self._on_switch(dict(event))

    def _record_ap_event(self, from_bssid: str, to_bssid: str, profile: str, why: str,
                         kind: str = "ap_steer") -> None:
        try:
            self.history.add_switch({
                "ts": self.clock(), "kind": kind, "from": profile, "to": profile,
                "from_bssid": from_bssid, "to_bssid": to_bssid, "old_score": None,
                "new_quality": None, "why": why,
            })
        except Exception:
            log.warning("could not persist access-point history", exc_info=True)

    def profiles(self, refresh: bool = False) -> list[Profile]:
        return self._get_profiles(None, refresh, strict=True)

    def request_profiles(self, refresh: bool = True, timeout: float = 10.0) -> list[Profile]:
        """Read saved profiles on the scheduler thread (for UI callers)."""
        if threading.current_thread() is self or not self.is_alive():
            return self.profiles(refresh=refresh)
        done = threading.Event()
        reply: dict = {}

        def respond(profiles=None, error=None) -> None:
            reply["profiles"] = profiles
            reply["error"] = error
            done.set()

        self.submit_command("profiles", refresh=refresh, reply=respond)
        deadline = time.monotonic() + max(0.1, float(timeout))
        while not done.wait(0.05):
            if self._stopping.is_set():
                raise WlanError("Scheduler stopped while reading saved networks")
            if time.monotonic() >= deadline:
                raise WlanError("Timed out reading saved networks")
        error = reply.get("error")
        if error is not None:
            if isinstance(error, WlanError):
                raise error
            raise WlanError(f"Could not read saved networks: {error}")
        return list(reply.get("profiles") or [])

    def _cmd_profiles(self, refresh: bool = True, reply=None) -> None:
        try:
            data = self.profiles(refresh=refresh)
        except Exception as exc:
            log.warning("could not refresh saved profiles: %s", exc)
            if reply is not None:
                reply(error=exc)
            return
        if reply is not None:
            reply(profiles=data)
        self._publish_snapshot()

    def _emit(self, status: dict) -> None:
        status.setdefault("ts", self.clock())
        with self._state_lock:
            self._last_status = dict(status)
        self._on_status(status)
        self._publish_snapshot()

    def _emit_note(self, note: str, **extra) -> None:
        status = dict(self._last_status) if self._last_status else {}
        status.update(extra)
        status["note"] = note
        self._emit(status)

    def _invalidate_conditions(self) -> None:
        invalidate = getattr(self.conditions, "invalidate", None)
        if invalidate is not None:
            invalidate()

    def _probe(self, speed_test: bool = False, interface: str | None = None):
        """Probe the captured adapter; paused work (speed tests) is downgraded consistently."""
        if interface is None:
            interface = self._active_interface
        return invoke_probe(self.probe_fn, interface=interface,
                            speed_test=bool(speed_test) and self._pause is None)

    def _set_pending_return(self, pending: dict | None) -> None:
        with self._state_lock:
            self._pending_return = dict(pending) if pending else None

    def _defer_interrupted_return(self, origin: str, attempted: str, iface: str) -> None:
        """Remember a return to restore on quit after a connect wait was aborted by shutdown."""
        actual = ""
        try:
            cur = self.wlan.current(iface)
            if cur is not None and cur.connected:
                actual = cur.profile
        except Exception:
            log.debug("could not inspect current network during shutdown", exc_info=True)
        source = actual if actual and actual != origin else attempted
        if source and source != origin:
            self._set_pending_return({"from": source, "to": origin})

    def _current(self, interface: str | None = None) -> CurrentConnection | None:
        """Keep using the same Wi-Fi adapter across operations when it is still connected."""
        if interface:
            cur = self.wlan.current(interface)
            if cur is not None and cur.connected:
                self._active_interface = cur.interface
            return cur
        if self._active_interface:
            cur = self.wlan.current(self._active_interface)
            if cur is not None and cur.connected:
                return cur
        cur = self.wlan.current()
        if cur is not None and cur.connected:
            self._active_interface = cur.interface
        elif cur is None or not cur.connected:
            self._active_interface = None
        return cur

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
                    info["bssid_congestion"] = channel_congestion(visible).get(
                        (bss.band, bss.channel), 0)
                if bss.rssi_dbm is not None:
                    info["rssi_dbm"] = bss.rssi_dbm
                for key in ("width_mhz", "phy", "max_rate_mbps", "vendor", "model", "features",
                            "channel_utilization", "station_count"):
                    value = getattr(bss, key)
                    if value not in (None, "", ()):
                        info[key] = value
        return info

    def _reset_steer(self) -> None:
        self._steer_pair = None
        self._steer_streak = 0

    def _steer_evidence(self, cur: CurrentConnection, visible: list[VisibleNetwork],
                        now: float) -> tuple[dict[str, float | None], float | None, set[str]]:
        since = now - self.STEER_EVIDENCE_MAX_AGE_S
        signals: dict[str, int | None] = {}
        for net in visible:
            if net.ssid != cur.ssid:
                continue
            for bss in net.bsses:
                bssid = (bss.bssid or "").strip().lower()
                if bssid:
                    signals[bssid] = bss.signal
        here = (cur.bssid or "").strip().lower()
        if here and here not in signals:
            signals[here] = cur.signal
        quality: dict[str, float | None] = {}
        failed: set[str] = set()
        for bssid, signal in signals.items():
            try:
                last = self.history.last_bss(bssid)
                if last is not None and not last.ok and now - last.ts <= self.cfg.steer_cooldown_s:
                    failed.add(bssid)
                entries = self.history.recent_bss(bssid, since=since)
            except Exception:
                entries, last = [], None
            if entries:
                try:
                    score = network_score(entries, signal, now, self.cfg.history_half_life_s)
                except Exception:
                    score = None
                if score is not None:
                    quality[bssid] = score
        return quality, quality.get(here), failed

    def _try_steer(self, cur: CurrentConnection, visible: list[VisibleNetwork], iface: str,
                   now: float, in_grace: bool, status: dict) -> bool:
        """Reconnect to a stronger access point of the same SSID once it has been stronger in a row."""
        if not getattr(self.wlan, "supports_bssid", False):
            self._reset_steer()
            return False
        self._steer_benched_until = {bssid: until for bssid, until in self._steer_benched_until.items()
                                     if until > now}
        quality, current_quality, failed = self._steer_evidence(cur, visible, now)
        target = steer_target(cur, visible, self.cfg, exclude=self._steer_benched_until,
                              bss_quality=quality, current_quality=current_quality, failed=failed)
        if target is None:
            self._reset_steer()
            status.pop("steer_evidence", None)
            return False
        status["steer_evidence"] = target.evidence
        pair = ((cur.bssid or "").strip().lower(), target.bssid)
        if pair == self._steer_pair:
            self._steer_streak += 1
        else:
            self._steer_pair, self._steer_streak = pair, 1
        if self._steer_streak < max(1, self.cfg.steer_checks_in_row):
            return False
        if now < self._steer_cooldown_until:
            return False
        pinned = bool(self.cfg.pinned_network and cur.profile == self.cfg.pinned_network)
        hold = "pinned network" if pinned else None
        if hold is None:
            hold = None if self.idle.is_idle() else (self.idle.busy_reason() or "system busy")
        if hold is None and in_grace:
            hold = "manual network choice"
        if hold:
            evidence = f" ({target.evidence})" if target.evidence else ""
            status["note"] = f"Stronger access point found, steer held: {hold}{evidence}"
            return False
        self._reset_steer()
        self._steer_cooldown_until = now + self.cfg.steer_cooldown_s
        old_signal = cur.signal
        evidence = f"; {target.evidence}" if target.evidence else ""
        decision_log.info("steer %s AP %s -> %s (signal %s%% -> %s%%)%s", cur.profile, cur.bssid,
                          target.bssid, old_signal, target.signal, f" [{target.evidence}]" if target.evidence else "")
        ok = self._connect(cur.profile, iface, bssid=target.bssid)
        after = self.wlan.current(iface) if ok else None
        if (not ok or after is None or not after.connected
                or (after.bssid or "").strip().lower() != target.bssid):
            self._steer_benched_until[target.bssid] = now + self.cfg.steer_cooldown_s
            status["note"] = (f"Could not steer to a stronger access point "
                              f"(signal {old_signal}% → {target.signal}%)")
            return False
        why = f"signal {old_signal}% → {target.signal}%{evidence}"
        self._record_ap_event(cur.bssid, target.bssid, cur.profile, why)
        self._clear_recommendation()
        status["note"] = f"Steered to a stronger access point (signal {old_signal}% → {target.signal}%{evidence})"
        for key in ("bssid", "band", "channel", "rssi_dbm", "rx_rate_mbps", "tx_rate_mbps",
                    "width_mhz", "phy", "max_rate_mbps", "vendor", "model", "features",
                    "channel_utilization", "station_count"):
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
        self._set_pending_return(None)
        self._clear_recommendation()
        grace = f"for {self.cfg.manual_grace_s}s" if self.cfg.manual_grace_s > 0 else "(grace disabled)"
        decision_log.info("network changed to %s (was %s); respecting manual choice %s",
                          cur.profile, previous, grace)

    def _stale_candidates(self, origin: str, profiles: list[Profile], iface: str) -> list[Candidate]:
        pool = self._candidates(profiles, self.wlan.visible_networks(iface), exclude=origin)
        stale = [c for c in pool if self._is_stale(c.profile.name)]
        return sorted(stale, key=lambda c: c.network.signal or 0, reverse=True)

    def _get_profiles(self, interface: str | None, refresh: bool = False,
                      strict: bool = False) -> list[Profile]:
        now = self.clock()
        stale = (self._profiles_at is None
                 or self._profiles_interface != interface
                 or now - self._profiles_at > self.PROFILE_REFRESH_S)
        if refresh or stale:
            try:
                self._profiles = list(self.wlan.profiles(interface))
                self._profiles_at = now
                self._profiles_interface = interface
            except WlanError:
                log.warning("could not read saved profiles", exc_info=True)
                if strict:
                    raise
        return list(self._profiles)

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

    @staticmethod
    def _safe_bss(profile: Profile, network: VisibleNetwork) -> Bss | None:
        safe = [b for b in network.bsses if not bss_security_problem(profile, b)]
        if network.bsses and not safe:
            return None
        return max(safe, key=lambda b: b.signal or 0, default=None)

    def _candidates(self, profiles: list[Profile], visible: list[VisibleNetwork], exclude: str) -> list[Candidate]:
        by_ssid: dict[str, list[VisibleNetwork]] = {}
        for n in visible:
            by_ssid.setdefault(n.ssid, []).append(n)
        result = []
        pinned = self.cfg.pinned_network if isinstance(self.cfg.pinned_network, str) else ""
        supports_bssid = bool(getattr(self.wlan, "supports_bssid", False))
        for p in profiles:
            # Pinned networks are never automatic targets. This single filter covers
            # normal and emergency decisions, idle/emergency sweeps and stale selection.
            if p.name == exclude or (pinned and p.name == pinned):
                continue
            nets = by_ssid.get(p.ssid, [])
            if ineligible_reason(p, nets, self.cfg):
                continue
            best_net = best_bss = None
            best_signal: int | None = None
            for n in nets:
                if security_mismatch(p, n) or not is_secure_auth(n.auth):
                    continue
                b = self._safe_bss(p, n)
                if n.bsses and b is None:
                    continue
                signal = visible_signal(p, n)
                rank = signal if signal is not None else -1
                best_rank = best_signal if best_signal is not None else -1
                if best_net is None or rank > best_rank:
                    best_signal, best_net, best_bss = signal, n, b
            if best_net is None:
                continue
            bssid = ""
            if (supports_bssid and best_bss is not None and best_bss.bssid
                    and any(bss_security_problem(p, b) for b in best_net.bsses)):
                bssid = best_bss.bssid
            result.append(Candidate(p, best_net, self._score(p.name, best_signal), bssid=bssid))
        return result

    def _warn_evil_twins(self, profiles, visible) -> None:
        for msg in evil_twin_warnings(profiles, visible):
            if msg not in self._warned:
                self._warned.add(msg)
                decision_log.warning(msg)
                self._on_warning(msg)

    def _maybe_prune_history(self) -> None:
        now = self.clock()
        last = self._last_history_prune
        if last is not None and last <= now < last + self.HISTORY_PRUNE_INTERVAL_S:
            return
        cutoff = now - self.cfg.history_keep_days * 86400
        try:
            self.history.prune(cutoff)
        except Exception:
            log.warning("could not prune history", exc_info=True)
        self._last_history_prune = now

    def _clear_recommendation(self) -> None:
        with self._state_lock:
            self._recommendation = None

    def _set_recommendation(self, target: Candidate, cur: CurrentConnection, current_score: float,
                            emergency: bool, why: str) -> dict:
        now = self.clock()
        with self._state_lock:
            old = self._recommendation
            same = (old is not None and old.get("profile") == target.profile.name
                    and old.get("from") == cur.profile and old.get("emergency") == emergency)
            if not same:
                self._recommendation_seq += 1
            rec = {
                "id": old["id"] if same and old is not None else self._recommendation_seq,
                "profile": target.profile.name, "ssid": target.profile.ssid or target.network.ssid,
                "from": cur.profile, "score": target.score, "current_score": current_score,
                "emergency": bool(emergency), "reason": why, "mode": self.cfg.mode,
                "ts": now, "created_ts": old.get("created_ts", now) if same and old is not None else now,
            }
            self._recommendation = rec
        return dict(rec)

    def _explain_candidates(self, current: str, profiles: list[Profile], visible: list[VisibleNetwork],
                            candidates: list[Candidate], current_score: float, emergency: bool,
                            now: float) -> list[dict]:
        by_name = {c.profile.name: c for c in candidates}
        by_ssid: dict[str, list[VisibleNetwork]] = {}
        for n in visible:
            by_ssid.setdefault(n.ssid, []).append(n)
        required = self.engine.required_score(current_score)
        failed_until = getattr(self.engine, "_failed_until", {})
        rows: list[dict] = []
        pinned = self.cfg.pinned_network if isinstance(self.cfg.pinned_network, str) else ""
        for p in profiles:
            if p.name == current:
                continue
            if pinned and p.name == pinned:
                rows.append({"profile": p.name, "ssid": p.ssid, "score": None,
                             "status": "pinned network; never selected automatically"})
                continue
            nets = by_ssid.get(p.ssid, [])
            reason = ineligible_reason(p, nets, self.cfg)
            if reason:
                rows.append({"profile": p.name, "ssid": p.ssid, "score": None, "status": reason})
                continue
            c = by_name.get(p.name)
            if c is None:
                rows.append({"profile": p.name, "ssid": p.ssid, "score": None, "status": "not eligible"})
                continue
            score = None if c.score is None else round(c.score, 1)
            bench = failed_until.get(p.name, 0.0)
            if score is None:
                status = "not tested yet"
            elif bench > now:
                status = f"recently failed ({int(bench - now + 0.999)}s left)"
            elif emergency:
                status = "usable now" if c.score > 0 else "also failed its last test"
            elif c.score < required:
                status = f"below required score {required:.0f}"
            else:
                status = "eligible"
            rows.append({"profile": p.name, "ssid": p.ssid, "score": score, "status": status})
        return rows

    def _handle_pending_return(self, cur: CurrentConnection) -> CurrentConnection:
        """Restore the original network after an interrupted sweep, once switching is safe again."""
        pending = self._pending_return
        if pending is None:
            return cur
        if cur.profile != pending["from"]:
            with self._state_lock:
                self._pending_return = None
            self._return_hold_note = None
            return cur
        if cur.profile == pending["to"]:
            with self._state_lock:
                self._pending_return = None
            self._return_hold_note = None
            return cur
        block = self.idle.switch_block_reason()
        if block:
            self._return_hold_note = f"Return to {pending['to']} held: {block}"
            return cur
        decision_log.info("idle sweep: returning to %s", pending["to"])
        if not self._connect(pending["to"], cur.interface):
            self._return_hold_note = f"Could not return to {pending['to']}; will retry"
            decision_log.warning("idle sweep: could not return to %s; will retry", pending["to"])
            return cur
        with self._state_lock:
            self._pending_return = None
        self._return_hold_note = None
        return self.wlan.current(cur.interface) or cur

    def _manual_status(self, cur: CurrentConnection | None, note: str, state: str = "good") -> dict:
        status: dict = {"state": state, "note": note}
        if cur is not None and cur.connected:
            status.update({
                "ssid": cur.ssid, "profile": cur.profile, "signal": cur.signal,
                "bssid": cur.bssid,
            })
            status.update(self._ap_status(cur, self._last_visible))
        else:
            status["state"] = "disconnected"
        return status

    def _refresh_caches(self, iface: str, refresh_profiles: bool = False) -> None:
        try:
            profiles = self._get_profiles(iface, refresh=refresh_profiles)
            visible = self.wlan.visible_networks(iface)
        except WlanError:
            log.warning("could not refresh Wi-Fi lists", exc_info=True)
            return
        with self._state_lock:
            self._last_profiles = list(profiles)
            self._last_visible = list(visible)

    def _cmd_connect(self, profile=None, bssid=None) -> None:
        profile = str(profile or "")
        bssid = str(bssid) if bssid else None
        if not profile:
            self._emit_note("No saved network selected")
            return
        cur = self._current()
        if cur is None:
            self._emit({"state": "disconnected", "note": "No Wi-Fi adapter found"})
            return
        iface = cur.interface
        old, old_bssid = cur.profile, cur.bssid
        old_score = float(self._last_status.get("score", 0) or 0)
        ok = self._connect(profile, iface, bssid=bssid)
        if not ok:
            self._resync_profile_seen(iface)
            if self._stopping.is_set():
                self._defer_interrupted_return(old, profile, iface)
                self._emit(self._manual_status(
                    cur, f"Connect to {profile} interrupted; will return to {old} on quit", "error"))
                return
            self._emit(self._manual_status(cur, f"Could not connect to {profile}", "error"))
            return
        after = self.wlan.current(iface) or cur
        with self._state_lock:
            self._pending_return = None
        self._clear_recommendation()
        if profile == old:
            why = "manual access point selection" if bssid else "manual reconnect"
            self._record_ap_event(old_bssid, after.bssid, profile, why,
                                  kind="manual_ap" if bssid else "manual")
            note = f"Connected to access point {after.bssid}" if bssid else f"Reconnected to {profile}"
            self._start_manual_grace()
        else:
            self._record_switch(old, profile, old_score, None, "manual selection", kind="manual",
                                from_bssid=old_bssid, to_bssid=after.bssid, interface=iface)
            self._start_manual_grace()
            note = f"Connected to {profile}"
        self._refresh_caches(iface, refresh_profiles=True)
        self._resync_profile_seen(iface)
        self._emit(self._manual_status(after, note))

    def _cmd_confirm(self, profile=None) -> None:
        with self._state_lock:
            rec = dict(self._recommendation) if self._recommendation else None
        if rec is None or (profile and rec.get("profile") != profile):
            self._emit_note("No matching switch recommendation")
            return
        cur = self._current()
        if cur is None or not cur.connected or cur.profile != rec.get("from"):
            self._clear_recommendation()
            self._emit_note("Recommendation is no longer current")
            return
        target = rec["profile"]
        # Re-check at execution time: pins, allow/deny lists or security can change
        # while a recommendation waits on screen.
        target_profile = next((p for p in self._get_profiles(cur.interface, refresh=True)
                               if p.name == target), None)
        target_bssid = ""
        if target_profile is None:
            eligible = "profile is no longer saved"
        elif self.cfg.pinned_network and target == self.cfg.pinned_network:
            eligible = "target is now pinned"
        elif (self.cfg.pinned_network and not rec.get("emergency")
              and cur.profile == self.cfg.pinned_network):
            eligible = "current network is now pinned"
        else:
            visible = self.wlan.visible_networks(cur.interface)
            nets = [n for n in visible if n.ssid == target_profile.ssid]
            eligible = ineligible_reason(target_profile, nets, self.cfg)
            if not eligible and getattr(self.wlan, "supports_bssid", False):
                all_bsses = [b for n in nets for b in n.bsses]
                safe = [b for b in all_bsses if not bss_security_problem(target_profile, b)]
                if any(bss_security_problem(target_profile, b) for b in all_bsses) and safe:
                    target_bssid = max(safe, key=lambda b: b.signal or 0).bssid
        if eligible:
            self._clear_recommendation()
            self._emit_note(f"Recommendation is no longer eligible: {eligible}")
            return
        old_score = float(rec.get("current_score") or 0)
        self._clear_recommendation()
        if self._stopping.is_set():
            self._defer_interrupted_return(cur.profile, target, cur.interface)
            self._emit(self._manual_status(cur, f"Confirm interrupted; will return to {cur.profile} on quit",
                                           "error"))
            return
        outcome = switch_and_verify(
            self.wlan, cur.interface, cur.profile, target, old_score,
            self._probe, self.history, self.engine, connect=self._connect,
            stop_check=self._stopping.is_set, target_bssid=target_bssid)
        if outcome.interrupted:
            self._defer_interrupted_return(cur.profile, target, cur.interface)
            self._emit(self._manual_status(cur, outcome.reason, "error"))
            return
        if outcome.switched:
            after_switch = self.wlan.current(cur.interface)
            self._record_switch(cur.profile, target, old_score, outcome.new_quality,
                                "confirmed recommendation", kind="confirmed",
                                from_bssid=cur.bssid,
                                to_bssid=after_switch.bssid if after_switch else "",
                                interface=cur.interface)
        self._resync_profile_seen(cur.interface)
        note = outcome.reason
        self._refresh_caches(cur.interface)
        after = self.wlan.current(cur.interface)
        status = self._manual_status(after, note,
                                     "good" if outcome.switched else "error")
        if not outcome.switched:
            status["state"] = "error"
        self._emit(status)

    def _cmd_dismiss(self) -> None:
        self._clear_recommendation()
        self._emit_note("Switch recommendation dismissed")

    @staticmethod
    def _bss_dict(b) -> dict:
        data = asdict(b)
        data["features"] = list(b.features)
        return data

    def _bss_snapshot(self, b, now: float, congestion: int | None = None) -> dict:
        data = self._bss_dict(b)
        if congestion is not None:
            data["bssid_congestion"] = congestion
        bssid = (getattr(b, "bssid", "") or "").strip().lower()
        if bssid:
            try:
                last = self.history.last_bss(bssid)
            except Exception:
                last = None
            if last is not None:
                data["measured_quality"] = round(sample_quality(last), 1)
                data["measured_at"] = last.ts
                data["measured_ok"] = bool(last.ok and not last.captive)
        return data

    def _build_snapshot(self) -> dict:
        now = self.clock()
        with self._state_lock:
            status = dict(self._last_status)
            profiles = list(self._last_profiles)
            visible = list(self._last_visible)
            decision = dict(self._last_decision)
            rec = dict(self._recommendation) if self._recommendation else None
            temp_until = self._temp_pause_until
            pending = dict(self._pending_return) if self._pending_return else None
            config_paused = bool(self.cfg.paused)
            mode = self.cfg.mode if self.cfg.mode in MODES else "automatic"
            pinned = self.cfg.pinned_network if isinstance(self.cfg.pinned_network, str) else ""
            last_switch = dict(self.last_switch) if self.last_switch else None
            engine_state = {
                "bad_streak": self.engine.bad_streak,
                "cooldown_left_s": self.engine.cooldown_left(),
                "last_switch": self.engine.last_switch,
                "undo_available": (last_switch is not None
                                   and now - last_switch["ts"] <= self.cfg.undo_window_s),
                "last_switch_event": last_switch,
            }
            settle_remaining = max(0.0, self._settle_until - now)
            manual_remaining = max(0.0, self._manual_until - now)
        try:
            switches = self.history.recent_switches(limit=100)
        except Exception:
            switches = []
        try:
            results = self.history.recent_results(limit=250)
        except Exception:
            results = []
        try:
            counts = self.history.counts()
        except Exception:
            counts = {"results": 0, "switches": 0}
        congestion = channel_congestion(visible)
        profiles_data = [{
            "name": p.name, "ssid": p.ssid, "auth": list(p.auth), "secure": p.secure,
            "connection_mode": p.connection_mode,
        } for p in profiles]
        visible_data = [{
            "ssid": n.ssid, "auth": n.auth, "encryption": n.encryption,
            "signal": n.signal,
            "bsses": [self._bss_snapshot(b, now, congestion.get((b.band, b.channel), 0)
                                         if b.channel else 0) for b in n.bsses],
        } for n in visible]
        temp_remaining = None if temp_until is None or now >= temp_until else max(0.0, temp_until - now)
        paused = bool(config_paused or temp_remaining)
        return {
            "ts": now,
            "status": status,
            "mode": mode,
            "paused": config_paused,
            "temp_pause_until": temp_until if temp_remaining is not None else None,
            "pause_remaining_s": temp_remaining,
            "any_pause": paused,
            "pinned_network": pinned,
            "backend": getattr(self.wlan, "backend", "unknown"),
            "profiles": profiles_data,
            "visible": visible_data,
            "switches": switches,
            "history": results,
            "recommendation": rec,
            "pending_return": pending,
            "decision": decision,
            "engine": engine_state,
            "counts": counts,
            "settle_remaining_s": settle_remaining,
            "manual_grace_remaining_s": manual_remaining,
        }

    def _publish_snapshot(self) -> None:
        try:
            self._on_snapshot(self._build_snapshot())
        except Exception:
            log.debug("could not publish dashboard snapshot", exc_info=True)

    def snapshot(self) -> dict:
        return self._build_snapshot()

    def tick(self, allow_actions: bool = True) -> None:
        self._next_delay = self.cfg.probe_interval_s
        if self._stopping.is_set():
            return
        self._maybe_prune_history()
        self._expire_temporary_pause()
        cur = self._current()
        if cur is None:
            self._last_decision = {"paused": not allow_actions}
            return self._emit({"state": "disconnected", "note": "No Wi-Fi adapter found"})
        iface = cur.interface
        self.idle.set_interface(iface)
        self.idle.sample()
        if not cur.connected or not cur.profile:
            self._last_decision = {"paused": not allow_actions}
            return self._emit({"state": "disconnected", "note": "Wi-Fi is not connected"})
        self._return_hold_note = None
        self._detect_manual_change(cur, self.clock())
        pending_active = False
        if allow_actions and not self._stopping.is_set():
            cur = self._handle_pending_return(cur)
            pending_active = self._pending_return is not None
        if self._stopping.is_set():
            return

        self._update_pause(cur)

        self._ticks += 1
        speed = (self._ticks - 1) % max(1, self.cfg.speed_test_every) == 0
        result = self._probe(speed_test=speed, interface=iface)
        if self._stopping.is_set():
            return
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
            if pending_active:
                status["note"] = self._return_hold_note or "Return to the previous network pending"
                self._next_delay = self.FAST_PROBE_INTERVAL_S
            else:
                self._next_delay = self.SETTLE_RECHECK_S
            self._last_decision = {"settling": True, "paused": False,
                                   "note": status["note"]}
            return self._emit(status)

        self.history.add(cur.profile, cur.bssid, result, signal=cur.signal)
        self.engine.record_quality(quality)

        profiles = self._get_profiles(iface)
        visible = self.wlan.visible_networks(iface)
        self._warn_evil_twins(profiles, visible)
        current_score = recent_score(quality, cur.signal)
        with self._state_lock:
            self._last_profiles = list(profiles)
            self._last_visible = list(visible)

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
            self._last_decision = {
                "paused": True, "emergency": not result.ok, "current_profile": cur.profile,
                "current_score": round(current_score, 1),
                "required_score": self.engine.required_score(current_score),
                "bad_streak": self.engine.bad_streak, "note": status["note"],
                "candidates": [],
            }
            return self._emit(status)

        if pending_active:
            pending = self._pending_return or {}
            self._reset_steer()
            status["note"] = self._return_hold_note or (
                f"Return to {pending.get('to', 'previous network')} pending")
            self._next_delay = self.FAST_PROBE_INTERVAL_S
            self._last_decision = {
                "pending_return": dict(pending), "outcome": status["note"],
                "current_profile": cur.profile, "current_score": round(current_score, 1),
                "required_score": self.engine.required_score(current_score),
                "bad_streak": self.engine.bad_streak,
            }
            return self._emit(status)
        if self._stopping.is_set():
            return

        emergency = not result.ok
        in_grace = self._in_manual_grace(now)
        block = self.idle.switch_block_reason()
        mode = self.cfg.mode if self.cfg.mode in MODES else "automatic"
        pinned = bool(self.cfg.pinned_network and cur.profile == self.cfg.pinned_network)
        candidates = self._candidates(profiles, visible, exclude=cur.profile)
        decision = self.engine.evaluate(cur.profile, current_score, candidates, emergency=emergency)
        status["note"] = decision.reason
        required = self.engine.required_score(current_score)
        explain_rows = self._explain_candidates(cur.profile, profiles, visible, candidates,
                                                current_score, emergency, now)
        decision_info = {
            "mode": mode, "emergency": emergency, "current_profile": cur.profile,
            "current_score": round(current_score, 1), "required_score": round(required, 1),
            "bad_streak": self.engine.bad_streak, "bad_checks_needed": self.cfg.bad_checks_in_row,
            "cooldown_left_s": round(self.engine.cooldown_left(), 1),
            "manual_grace_left_s": round(max(0.0, self._manual_until - now), 1),
            "in_grace": in_grace, "block": block, "pinned": pinned,
            "paused": bool(self.cfg.paused or self._temporary_pause_active(now)),
            "pause_remaining_s": self._temporary_pause_remaining(now),
            "decision": decision.reason, "target": decision.target.profile.name if decision.target else None,
            "will_switch": False, "candidates": explain_rows, "outcome": "",
        }
        moved = False
        swept = False
        attempt_failed = False
        new_recommendation = False
        if self._stopping.is_set():
            return

        if decision.switch and decision.target:
            target = decision.target
            if mode == "manual":
                hold = None
                if not emergency:
                    if pinned:
                        hold = "pinned network"
                    elif in_grace:
                        hold = "manual network choice"
                if hold:
                    status["note"] = f"Better network found, switch held: {hold}"
                else:
                    self._set_recommendation(target, cur, current_score, emergency, decision.reason)
                    new_recommendation = True
                    prefix = "Emergency recommendation" if emergency else "Recommendation"
                    status["note"] = f"Manual mode: {prefix} — {decision.reason}"
            elif emergency:
                if block:
                    status["note"] = f"Connection is down, switch held: {block}"
                else:
                    outcome = switch_and_verify(
                        self.wlan, iface, cur.profile, target.profile.name, current_score,
                        self._probe, self.history, self.engine, connect=self._connect,
                        stop_check=self._stopping.is_set, target_bssid=target.bssid)
                    status["note"] = outcome.reason
                    decision_info["will_switch"] = True
                    if outcome.interrupted:
                        self._defer_interrupted_return(cur.profile, target.profile.name, iface)
                        decision_info["outcome"] = status["note"]
                        with self._state_lock:
                            self._last_decision = decision_info
                        return self._emit(status)
                    attempt_failed = not outcome.switched
                    if outcome.switched:
                        after_switch = self.wlan.current(iface)
                        self._record_switch(cur.profile, target.profile.name, current_score,
                                            outcome.new_quality, "connection was down",
                                            from_bssid=cur.bssid,
                                            to_bssid=after_switch.bssid if after_switch else "",
                                            interface=iface)
                        moved = True
                    self._resync_profile_seen(iface)
            else:
                hold = "pinned network" if pinned else None
                if mode == "automatic":
                    if hold is None:
                        hold = None if self.idle.is_idle() else (self.idle.busy_reason() or "system busy")
                    if hold is None and in_grace:
                        hold = "manual network choice"
                else:
                    if hold is None and in_grace:
                        hold = "manual network choice"
                if hold:
                    status["note"] = f"Better network found, switch held: {hold}"
                elif mode == "confirm":
                    self._set_recommendation(target, cur, current_score, False, decision.reason)
                    new_recommendation = True
                    status["note"] = f"Confirm switch: {decision.reason}"
                else:
                    outcome = switch_and_verify(
                        self.wlan, iface, cur.profile, target.profile.name, current_score,
                        self._probe, self.history, self.engine, connect=self._connect,
                        stop_check=self._stopping.is_set, target_bssid=target.bssid)
                    status["note"] = outcome.reason
                    decision_info["will_switch"] = True
                    if outcome.interrupted:
                        self._defer_interrupted_return(cur.profile, target.profile.name, iface)
                        decision_info["outcome"] = status["note"]
                        with self._state_lock:
                            self._last_decision = decision_info
                        return self._emit(status)
                    attempt_failed = not outcome.switched
                    if outcome.switched:
                        after_switch = self.wlan.current(iface)
                        self._record_switch(cur.profile, target.profile.name, current_score,
                                            outcome.new_quality, "connection was bad",
                                            from_bssid=cur.bssid,
                                            to_bssid=after_switch.bssid if after_switch else "",
                                            interface=iface)
                        moved = True
                    self._resync_profile_seen(iface)
        elif (self._stopping.is_set()):
            return
        elif emergency and mode != "manual" and not block and \
                self._stale_candidates(cur.profile, profiles, iface):
            note, moved = self._sweep(cur.profile, current_score, profiles, iface, emergency=True)
            swept = True
            if note:
                status["note"] = note
        elif (mode == "automatic" and not pinned
              and not self._stopping.is_set()
              and now - self._last_sweep >= self.cfg.sweep_interval_s
              and not in_grace and self.idle.is_idle()):
            if self._pause:
                if not emergency:
                    status["note"] = f"{status['note']}; idle testing paused: {self._pause}"
            else:
                note, moved = self._sweep(cur.profile, current_score, profiles, iface)
                swept = bool(note) or moved
                if note:
                    status["note"] = note

        if not new_recommendation:
            self._clear_recommendation()

        if mode == "automatic" and not emergency and not decision.switch and not moved \
                and not swept and not attempt_failed and not self._stopping.is_set():
            self._try_steer(cur, visible, iface, now, in_grace, status)
        else:
            self._reset_steer()

        fast = False
        if self._stopping.is_set():
            pass
        elif emergency and not moved:
            ready_positive = any(c.score > 0 for c in self.engine.ready_candidates(cur.profile, candidates))
            fast = ready_positive or bool(self._stale_candidates(cur.profile, profiles, iface))
        elif not moved:
            if attempt_failed:
                ready = self.engine.ready_candidates(cur.profile, candidates)
                fast = any(c.score >= required for c in ready)
            elif mode == "automatic" and (
                    quality < self.cfg.bad_quality and not in_grace and self.idle.is_idle()
                    and self.engine.bad_streak < self.cfg.bad_checks_in_row):
                fast = True
        if fast:
            self._next_delay = self.FAST_PROBE_INTERVAL_S

        decision_info["outcome"] = status.get("note", "")
        with self._state_lock:
            current_recommendation = (dict(self._recommendation)
                                      if self._recommendation is not None else None)
        if current_recommendation is not None:
            status["recommendation"] = current_recommendation
            decision_info["recommendation"] = dict(current_recommendation)
        with self._state_lock:
            self._last_decision = decision_info
        self._emit(status)

    def _sweep(self, origin: str, origin_score: float, profiles: list[Profile], iface: str,
               emergency: bool = False) -> tuple[str, bool]:
        """While idle (or in an emergency), test stale networks, then stay on the best one."""
        self._last_sweep = self.clock()
        start = self.wlan.current(iface)
        origin_bssid = start.bssid if start is not None and start.profile == origin else ""
        stale = self._stale_candidates(origin, profiles, iface)[: self.cfg.max_tests_per_sweep]
        if not stale:
            return "", False
        tested = []
        interrupted = False
        pinned_origin = bool(not emergency and self.cfg.pinned_network
                             and origin == self.cfg.pinned_network)
        for c in stale:
            blocked = self.idle.switch_block_reason() is not None if emergency else not self.idle.is_idle()
            mode_allows = (self.cfg.mode != "manual" and
                           (emergency or self.cfg.mode == "automatic"))
            name = c.profile.name
            pinned_target = bool(self.cfg.pinned_network and name == self.cfg.pinned_network)
            if (self._stopping.is_set() or self.cfg.paused or blocked or not mode_allows
                    or pinned_origin or pinned_target):
                interrupted = True
                break
            decision_log.info("%s sweep: testing %s", "emergency" if emergency else "idle", name)
            if not self._connect(name, iface, bssid=c.bssid or None):
                if self._stopping.is_set():
                    interrupted = True
                    break
                self.history.add(name, "", ProbeResult.failed("connect failed"))
                continue
            if self._stopping.is_set():
                interrupted = True
                break
            now_on = self.wlan.current(iface)
            if self._stopping.is_set():
                interrupted = True
                break
            result = self._probe(speed_test=True, interface=iface)
            if self._stopping.is_set():
                interrupted = True
                break
            self.history.add(name, now_on.bssid if now_on else "", result,
                             signal=now_on.signal if now_on else None)
            tested.append(name)

        if interrupted or self._stopping.is_set():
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
            connected = (on_name == best.profile.name
                         or self._connect(best.profile.name, iface, bssid=best.bssid or None))
            if self._stopping.is_set():
                self._defer_interrupted_return(origin, best.profile.name, iface)
                label = "Emergency test" if emergency else "Idle test"
                log.info("%s sweep interrupted by shutdown; return to %s deferred to quit cleanup",
                         "emergency" if emergency else "idle", origin)
                return f"{label} interrupted; will return to {origin} on quit", False
            if connected:
                self.engine.note_switch()
                label = "Emergency test" if emergency else "Idle test"
                decision_log.info("%s: staying on %s (%.0f vs %.0f)", label.lower(), best.profile.name,
                                  best.score, origin_score)
                after_switch = self.wlan.current(iface)
                self._record_switch(origin, best.profile.name, origin_score, best.score,
                                    "emergency test found working network" if emergency
                                    else "idle test found better",
                                    from_bssid=origin_bssid,
                                    to_bssid=after_switch.bssid if after_switch else "",
                                    interface=iface)
                return f"{label}: moved to {best.profile.name}", True
        if on_name != origin:
            if not self._connect(origin, iface):
                self._set_pending_return({"from": on_name, "to": origin})
                decision_log.warning("%s sweep: could not return to %s; will retry",
                                     "emergency" if emergency else "idle", origin)
                label = "Emergency test" if emergency else "Idle test"
                return f"{label}: return to {origin} pending; will retry", False
        if tested:
            label = "Emergency test" if emergency else "Idle test"
            return f"{label}: checked {', '.join(tested)}; staying on {origin}", False
        return "", False

    def _abort_sweep(self, origin: str, on_name: str, iface: str, emergency: bool = False) -> str:
        """Never move to a better network after an interruption; return to the origin network."""
        label = "Emergency test" if emergency else "Idle test"
        if on_name == origin:
            return f"{label} interrupted; staying on {origin}"
        if self._stopping.is_set():
            self._set_pending_return({"from": on_name, "to": origin})
            log.info("%s sweep interrupted by shutdown; return to %s deferred to quit cleanup",
                     "emergency" if emergency else "idle", origin)
            return f"{label} interrupted; will return to {origin} on quit"
        if self.idle.switch_block_reason():
            self._set_pending_return({"from": on_name, "to": origin})
            decision_log.info("%s sweep interrupted; will return to %s once clear",
                              "emergency" if emergency else "idle", origin)
            return f"{label} interrupted; will return to {origin}"
        if not self._connect(origin, iface):
            self._set_pending_return({"from": on_name, "to": origin})
            decision_log.warning("%s sweep: could not return to %s; will retry",
                                 "emergency" if emergency else "idle", origin)
            return f"{label} interrupted; could not return to {origin} yet"
        return f"{label} interrupted; back on {origin}"
