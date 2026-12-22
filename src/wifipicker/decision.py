"""When to switch: bad streak, margin, cooldown, security rules. Plus switch-and-verify with rollback."""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .config import Config
from .log import decision_log
from .probe import ProbeResult, invoke_probe
from .scoring import recent_score, sample_quality
from .wlan import Profile, VisibleNetwork, bss_security_problem, is_secure_auth, weaker_security


@dataclass
class Candidate:
    profile: Profile
    network: VisibleNetwork
    score: float | None
    bssid: str = ""


@dataclass
class Decision:
    switch: bool
    reason: str
    target: Candidate | None = None


@dataclass
class SwitchOutcome:
    switched: bool
    rolled_back: bool
    reason: str
    new_quality: float | None = None
    final_profile: str = ""
    interrupted: bool = False


def security_mismatch(profile: Profile, network: VisibleNetwork) -> bool:
    if not network.auth or not profile.auth:
        return False
    return all(weaker_security(expected, network.auth) for expected in profile.auth)


def visible_signal(profile: Profile, network: VisibleNetwork) -> int | None:
    """Strongest signal among this network's APs whose security matches the profile."""
    if not network.bsses:
        return network.signal
    values = [b.signal for b in network.bsses
              if b.signal is not None and not bss_security_problem(profile, b)]
    return max(values) if values else None


def evil_twin_warnings(profiles: list[Profile], visible: list[VisibleNetwork]) -> list[str]:
    warnings = []
    for p in profiles:
        for n in visible:
            if n.ssid != p.ssid:
                continue
            if security_mismatch(p, n):
                warnings.append(
                    f'"{n.ssid}" is visible with {n.auth or "unknown"} security, but your saved profile uses '
                    f'{"/".join(p.auth) or "unknown"}. It may be a fake copy of the network.'
                )
                continue
            for bss in n.bsses:
                if bss_security_problem(p, bss):
                    warnings.append(
                        f'Access point {bss.bssid} for "{n.ssid}" advertises {bss.auth} security, '
                        f'which is weaker than or different from your saved profile '
                        f'({"/".join(p.auth) or "unknown"}). It may be a fake copy of the network.'
                    )
    return warnings


def ineligible_reason(profile: Profile, networks: list[VisibleNetwork], cfg: Config) -> str | None:
    if profile.name in cfg.deny_list:
        return "on deny list"
    if cfg.allow_list and profile.name not in cfg.allow_list:
        return "not on allow list"
    if not profile.secure:
        return "saved profile is not WPA2/WPA3"
    if not networks:
        return "not visible"
    usable = [n for n in networks
              if not security_mismatch(profile, n) and is_secure_auth(n.auth)
              and not (n.bsses and all(bss_security_problem(profile, b) for b in n.bsses))]
    if not usable:
        return "visible security type differs from saved profile"
    if max((visible_signal(profile, n) or 0) for n in usable) < cfg.min_signal:
        return "weak signal"
    return None


class DecisionEngine:
    def __init__(self, cfg: Config, clock: Callable[[], float] = time.time) -> None:
        self.cfg = cfg
        self.clock = clock
        self.bad_streak = 0
        self.last_switch: float | None = None
        self._failed_until: dict[str, float] = {}

    def record_quality(self, quality: float) -> None:
        self.bad_streak = self.bad_streak + 1 if quality < self.cfg.bad_quality else 0

    def cooldown_left(self) -> float:
        if self.last_switch is None:
            return 0.0
        return max(0.0, self.cfg.cooldown_s - (self.clock() - self.last_switch))

    def note_switch(self) -> None:
        self.last_switch = self.clock()
        self.bad_streak = 0

    def note_failed(self, name: str) -> None:
        """Benched a candidate that could not be joined or verified; others stay eligible."""
        self._failed_until[name] = self.clock() + self.cfg.cooldown_s

    def required_score(self, current_score: float) -> float:
        return min(100.0, max(self.cfg.min_good_score, current_score * (1 + self.cfg.switch_margin)))

    def ready_candidates(self, current: str, candidates: list[Candidate]) -> list[Candidate]:
        """Scored alternatives, excluding the current network and recently failed targets."""
        now = self.clock()
        return [c for c in candidates if c.profile.name != current and c.score is not None
                and self._failed_until.get(c.profile.name, 0.0) <= now]

    def evaluate(self, current: str, current_score: float, candidates: list[Candidate],
                 emergency: bool = False) -> Decision:
        if not emergency:
            need = self.cfg.bad_checks_in_row
            if self.bad_streak < need:
                return Decision(False, "Current network is fine" if self.bad_streak == 0
                                else f"Current network bad {self.bad_streak}/{need} checks")
            left = self.cooldown_left()
            if left > 0:
                return Decision(False, f"Cooldown: {int(left)}s until next switch")
        scored = [c for c in candidates if c.profile.name != current and c.score is not None]
        if not scored:
            return Decision(False, "Current network is bad, no tested alternative yet")
        ready = [c for c in self.ready_candidates(current, candidates) if c.score is not None]
        if not ready:
            return Decision(False, "Current network is bad, every tested alternative recently failed")
        best = max(ready, key=lambda c: c.score if c.score is not None else float("-inf"))
        best_score = best.score
        assert best_score is not None
        if emergency:
            if best_score <= 0:
                return Decision(False, f"Best alternative {best.profile.name} also failed its last test")
            return Decision(True, f"Emergency switch to {best.profile.name} (score {best_score:.0f})",
                            best)
        required = self.required_score(current_score)
        if best_score < required:
            return Decision(
                False,
                f"Best alternative {best.profile.name} scores {best_score:.0f}, "
                f"needs {required:.0f}",
            )
        return Decision(True, f"Switching to {best.profile.name} ({best_score:.0f} vs {current_score:.0f})",
                        best)


def _actual_profile(wlan: Any, interface: str, fallback: str = "") -> str:
    """Read the network the adapter is really on after a rollback attempt."""
    try:
        cur = wlan.current(interface)
    except Exception:
        return fallback
    if cur is not None and getattr(cur, "connected", False) and getattr(cur, "profile", ""):
        return str(cur.profile)
    return fallback


def switch_and_verify(wlan: Any, interface: str, old_profile: str, target_profile: str,
                      old_score: float, probe_fn: Callable[..., ProbeResult], history: Any,
                      engine: DecisionEngine, connect: Callable[..., bool] | None = None,
                      stop_check: Callable[[], object] | None = None,
                      target_bssid: str = "") -> SwitchOutcome:
    """Connect to the winner, probe it on the same adapter, and roll back if it is worse."""
    connect = connect or wlan.connect
    if stop_check is not None:
        def stopping() -> bool:
            return bool(stop_check())
    else:
        def stopping() -> bool:
            return False

    def interrupted(reason: str, new_quality: float | None = None, rolled_back: bool = False,
                    final_profile: str = "") -> SwitchOutcome:
        decision_log.info("switch %s -> %s interrupted by shutdown; %s", old_profile, target_profile,
                          "will restore on quit" if final_profile != old_profile else "already on origin")
        return SwitchOutcome(False, rolled_back, reason, new_quality,
                             final_profile=final_profile, interrupted=True)

    decision_log.info("switch %s -> %s (old score %.0f)", old_profile, target_profile, old_score)
    if stopping():
        return interrupted(f"Switch to {target_profile} cancelled; still on {old_profile}",
                           final_profile=old_profile)
    joined = (connect(target_profile, interface, bssid=target_bssid) if target_bssid
              else connect(target_profile, interface))
    if not joined:
        if stopping():
            return interrupted(
                f"Switch to {target_profile} interrupted; return to {old_profile} deferred to quit cleanup",
                final_profile=_actual_profile(wlan, interface))
        history.add(target_profile, "", ProbeResult.failed("connect failed"))
        engine.note_failed(target_profile)
        back = connect(old_profile, interface)
        if not back and stopping():
            return interrupted(
                f"Could not join {target_profile}; return to {old_profile} interrupted by shutdown",
                rolled_back=True, final_profile=_actual_profile(wlan, interface))
        decision_log.warning("could not connect to %s, rollback %s", target_profile, "ok" if back else "FAILED")
        reason = (f"Could not join {target_profile}; back on {old_profile}" if back
                  else f"Could not join {target_profile}; could not return to {old_profile}")
        final = old_profile if back else _actual_profile(wlan, interface)
        return SwitchOutcome(False, True, reason, final_profile=final)
    if stopping():
        return interrupted(
            f"Switch to {target_profile} interrupted; return to {old_profile} deferred to quit cleanup",
            final_profile=target_profile)
    cur = wlan.current(interface)
    result = invoke_probe(probe_fn, interface=interface, speed_test=True)
    if stopping():
        return interrupted(
            f"Switch to {target_profile} verification interrupted; return to {old_profile} deferred to quit cleanup",
            final_profile=_actual_profile(wlan, interface, target_profile))
    history.add(target_profile, cur.bssid if cur else "", result,
                signal=cur.signal if cur else None)
    quality = sample_quality(result)
    new_score = recent_score(quality, cur.signal if cur else None)
    if not result.ok or new_score < old_score:
        detail = (f"{target_profile} failed its test ({result.error or 'unreachable'})"
                  if not result.ok else f"{target_profile} was worse ({new_score:.0f})")
        if stopping():
            return interrupted(
                f"{detail}; return to {old_profile} deferred to quit cleanup",
                new_score, final_profile=_actual_profile(wlan, interface, target_profile))
        back = connect(old_profile, interface)
        if not back and stopping():
            return interrupted(
                f"{detail}; return to {old_profile} interrupted by shutdown",
                new_score, rolled_back=True, final_profile=_actual_profile(wlan, interface))
        engine.note_failed(target_profile)
        decision_log.warning("%s, rollback %s", detail, "ok" if back else "FAILED")
        reason = (f"{detail}; back on {old_profile}" if back
                  else f"{detail}; could not return to {old_profile}")
        final = old_profile if back else _actual_profile(wlan, interface)
        return SwitchOutcome(False, True, reason, new_score, final_profile=final)
    if stopping():
        return interrupted(
            f"Switch to {target_profile} completed during shutdown; return to {old_profile} deferred to quit cleanup",
            new_score, final_profile=target_profile)
    engine.note_switch()
    decision_log.info("switched to %s, quality %.0f", target_profile, new_score)
    return SwitchOutcome(True, False, f"Switched to {target_profile} (quality {new_score:.0f})",
                         new_score, final_profile=target_profile)
