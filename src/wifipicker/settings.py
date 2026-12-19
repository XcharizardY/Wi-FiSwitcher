"""What the Settings window shows, in friendly units, and how values map back to Config. Qt-free."""
from __future__ import annotations

from dataclasses import dataclass

from .config import CONFIG_LIMITS, Config


@dataclass(frozen=True)
class Setting:
    field: str
    label: str
    unit: str
    minimum: float
    maximum: float
    scale: float = 1.0
    decimals: int = 0
    help: str = ""


def _setting(field: str, label: str, unit: str, *, scale: float = 1.0, decimals: int = 0,
             help: str = "") -> Setting:
    low, high = CONFIG_LIMITS[field]
    lo, hi = round(low * scale, 6), round(high * scale, 6)
    if not decimals:
        lo, hi = int(round(lo)), int(round(hi))
    return Setting(field, label, unit, lo, hi, scale=scale, decimals=decimals, help=help)


SECTIONS: list[tuple[str, list[Setting]]] = [
    ("Checking", [
        _setting("probe_interval_s", "Check connection every", "s"),
        _setting("speed_test_every", "Run a speed test every", "checks"),
    ]),
    ("Switching", [
        _setting("bad_quality", "Connection is bad below", "quality"),
        _setting("bad_checks_in_row", "Bad checks in a row before switching", "checks"),
        _setting("switch_margin", "Other network must be better by", "%", scale=100),
        _setting("min_good_score", "Never switch to a network scoring below", "score"),
        _setting("cooldown_s", "Wait between switches", "min", scale=1 / 60),
        _setting("manual_grace_s", "Respect manual network choice for", "min", scale=1 / 60),
        _setting("min_signal", "Ignore networks with signal below", "%"),
    ]),
    ("Testing other networks while idle", [
        _setting("idle_after_s", "You count as idle after", "min", scale=1 / 60),
        _setting("idle_max_traffic_kBps", "and network traffic under", "kB/s"),
        _setting("sweep_interval_s", "Test other networks at most every", "min", scale=1 / 60),
        _setting("stale_after_s", "Retest a network after", "h", scale=1 / 3600),
        _setting("max_tests_per_sweep", "Networks tested per idle round", "networks"),
    ]),
    ("Access points", [
        _setting("steer_signal_gap", "Steer to a stronger access point at least this much stronger", "%"),
        _setting("steer_checks_in_row", "Checks in a row before steering", "checks"),
        _setting("steer_cooldown_s", "Wait between access point steers", "min", scale=1 / 60),
    ]),
    ("Data & battery", [
        _setting("battery_pause_pct", "Pause speed tests and idle tests on battery at or below", "%"),
    ]),
    ("History", [
        _setting("history_half_life_s", "Older results count half as much after", "h", scale=1 / 3600),
        _setting("history_keep_days", "Keep history for", "days"),
    ]),
]

ALL_SETTINGS = [s for _, items in SECTIONS for s in items]


def display_value(cfg: Config, s: Setting) -> float:
    return round(getattr(cfg, s.field) * s.scale, s.decimals)


def apply_values(cfg: Config, values: dict[str, float]) -> None:
    """Clamp each displayed value to its range and store it in Config units."""
    for s in ALL_SETTINGS:
        if s.field not in values:
            continue
        shown = min(max(float(values[s.field]), s.minimum), s.maximum)
        stored = shown / s.scale
        current = getattr(cfg, s.field)
        setattr(cfg, s.field, int(round(stored)) if isinstance(current, int) else stored)
