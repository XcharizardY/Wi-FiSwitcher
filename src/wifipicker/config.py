"""JSON settings: intervals, thresholds, allow/deny lists."""
from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

MODES = ("automatic", "confirm", "manual")

# Single source of truth for numeric bounds (in config units). The Settings dialog
# displays these after scaling, and load_config clamps hand-edited values to them.
CONFIG_LIMITS: dict[str, tuple[float, float]] = {
    "probe_interval_s": (15, 600),
    "speed_test_every": (1, 100),
    "bad_quality": (0, 100),
    "bad_checks_in_row": (1, 20),
    "switch_margin": (0.05, 2.0),
    "min_good_score": (0, 100),
    "cooldown_s": (60, 14400),
    "manual_grace_s": (0, 21600),
    "min_signal": (0, 100),
    "idle_after_s": (60, 7200),
    "idle_max_traffic_kBps": (0, 100000),
    "sweep_interval_s": (300, 86400),
    "stale_after_s": (3600, 604800),
    "max_tests_per_sweep": (0, 10),
    "history_half_life_s": (3600, 2592000),
    "history_keep_days": (1, 365),
    "undo_window_s": (10, 3600),
    "battery_pause_pct": (0, 100),
    "steer_signal_gap": (5, 80),
    "steer_checks_in_row": (1, 10),
    "steer_cooldown_s": (60, 86400),
}


@dataclass
class Config:
    probe_interval_s: int = 45
    speed_test_every: int = 10
    bad_quality: float = 40.0
    bad_checks_in_row: int = 3
    switch_margin: float = 0.30
    min_good_score: float = 50.0
    cooldown_s: int = 900
    manual_grace_s: int = 1800
    min_signal: int = 30
    idle_after_s: int = 300
    idle_max_traffic_kBps: float = 50.0
    sweep_interval_s: int = 1800
    stale_after_s: int = 21600
    max_tests_per_sweep: int = 2
    history_half_life_s: int = 86400
    history_keep_days: int = 30
    allow_list: list[str] = field(default_factory=list)
    deny_list: list[str] = field(default_factory=list)
    paused: bool = False
    notify_switches: bool = True
    avoid_metered_data: bool = True
    battery_pause_pct: int = 20
    steer_same_ssid: bool = True
    steer_signal_gap: int = 20
    steer_checks_in_row: int = 2
    steer_cooldown_s: int = 600
    undo_window_s: int = 300
    mode: str = "automatic"
    pinned_network: str = ""


def app_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    path = Path(base) / "WifiPicker"
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_config(path: Path) -> Config:
    cfg = Config()
    try:
        # Accept a UTF-8 BOM from Windows editors/PowerShell; otherwise the whole
        # config would be ignored and the app would silently run with defaults.
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for f in fields(Config):
        if f.name not in data:
            continue
        value, default = data[f.name], getattr(cfg, f.name)
        if isinstance(default, bool):
            if isinstance(value, bool):
                setattr(cfg, f.name, value)
        elif isinstance(default, (int, float)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                continue
            low, high = CONFIG_LIMITS.get(f.name, (0, math.inf))
            clamped = min(max(value, low), high)
            setattr(cfg, f.name, int(round(clamped)) if isinstance(default, int) else float(clamped))
        elif isinstance(default, list) and isinstance(value, list) and \
                all(isinstance(v, str) for v in value):
            setattr(cfg, f.name, list(value))
        elif isinstance(default, str) and isinstance(value, str):
            if f.name == "mode":
                if value in MODES:
                    setattr(cfg, f.name, value)
            elif f.name == "pinned_network":
                if len(value) <= 256 and all(ord(c) >= 32 for c in value):
                    setattr(cfg, f.name, value)
    return cfg


def save_config(cfg: Config, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(cfg), indent=2), encoding="utf-8")
    tmp.replace(path)
