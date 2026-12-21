import json
from dataclasses import fields

import pytest

from wifipicker.config import CONFIG_LIMITS, MODES, Config, load_config, save_config
from wifipicker.settings import ALL_SETTINGS, display_value


def _write(tmp_path, data):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_missing_or_broken_config_falls_back_to_defaults(tmp_path):
    assert load_config(tmp_path / "missing.json") == Config()
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert load_config(broken) == Config()


def test_utf8_bom_config_is_not_ignored(tmp_path):
    path = tmp_path / "config.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(
        {"mode": "manual", "paused": True, "notify_switches": False}).encode("utf-8"))
    cfg = load_config(path)
    assert cfg.mode == "manual"
    assert cfg.paused is True
    assert cfg.notify_switches is False


def test_numeric_values_are_clamped(tmp_path):
    cfg = load_config(_write(tmp_path, {
        "probe_interval_s": 0,
        "history_half_life_s": 0,
        "undo_window_s": 1,
        "cooldown_s": -5,
        "switch_margin": 99,
        "idle_after_s": 10 ** 9,
    }))
    assert cfg.probe_interval_s == 15
    assert cfg.history_half_life_s == 3600
    assert cfg.undo_window_s == 10
    assert cfg.cooldown_s == 60
    assert cfg.switch_margin == 2.0
    assert cfg.idle_after_s == 7200


def test_non_finite_and_wrong_types_fall_back(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        '{"probe_interval_s": Infinity, "history_half_life_s": NaN, "bad_quality": "high", '
        '"cooldown_s": true, "paused": 1, "allow_list": [1, 2], "deny_list": ["Bad"]}',
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.probe_interval_s == Config().probe_interval_s
    assert cfg.history_half_life_s == Config().history_half_life_s
    assert cfg.bad_quality == Config().bad_quality
    assert cfg.cooldown_s == Config().cooldown_s
    assert cfg.paused is False
    assert cfg.allow_list == []
    assert cfg.deny_list == ["Bad"]


def test_manual_grace_is_clamped(tmp_path):
    assert load_config(_write(tmp_path, {"manual_grace_s": -10})).manual_grace_s == 0
    assert load_config(_write(tmp_path, {"manual_grace_s": 10 ** 9})).manual_grace_s == 21600
    assert load_config(_write(tmp_path, {"manual_grace_s": 900})).manual_grace_s == 900


def test_battery_and_metered_settings_are_validated(tmp_path):
    assert load_config(_write(tmp_path, {"battery_pause_pct": -5})).battery_pause_pct == 0
    assert load_config(_write(tmp_path, {"battery_pause_pct": 150})).battery_pause_pct == 100
    assert load_config(_write(tmp_path, {"battery_pause_pct": 35})).battery_pause_pct == 35
    assert load_config(_write(tmp_path, {"battery_pause_pct": "high"})).battery_pause_pct == 20
    assert load_config(_write(tmp_path, {"avoid_metered_data": False})).avoid_metered_data is False
    assert load_config(_write(tmp_path, {"avoid_metered_data": 1})).avoid_metered_data is True
    assert Config().avoid_metered_data is True and Config().battery_pause_pct == 20


def test_steering_settings_are_validated(tmp_path):
    defaults = Config()
    assert defaults.steer_same_ssid is True and defaults.steer_signal_gap == 20
    assert defaults.steer_checks_in_row == 2 and defaults.steer_cooldown_s == 600
    cfg = load_config(_write(tmp_path, {
        "steer_same_ssid": False, "steer_signal_gap": 0, "steer_checks_in_row": 99,
        "steer_cooldown_s": 1,
    }))
    assert cfg.steer_same_ssid is False
    assert cfg.steer_signal_gap == 5 and cfg.steer_checks_in_row == 10 and cfg.steer_cooldown_s == 60
    cfg = load_config(_write(tmp_path, {
        "steer_signal_gap": 999, "steer_checks_in_row": 0, "steer_cooldown_s": 10 ** 9,
    }))
    assert cfg.steer_signal_gap == 80 and cfg.steer_checks_in_row == 1 and cfg.steer_cooldown_s == 86400
    cfg = load_config(_write(tmp_path, {
        "steer_same_ssid": 0, "steer_signal_gap": "lots", "steer_checks_in_row": True,
        "steer_cooldown_s": None,
    }))
    assert cfg.steer_same_ssid is True and cfg.steer_signal_gap == 20
    assert cfg.steer_checks_in_row == 2 and cfg.steer_cooldown_s == 600


def test_every_numeric_config_field_has_limits():
    numeric = {
        f.name for f in fields(Config)
        if isinstance(getattr(Config(), f.name), (int, float))
        and not isinstance(getattr(Config(), f.name), bool)
    }
    assert numeric == set(CONFIG_LIMITS)


def test_settings_ranges_match_config_limits():
    for s in ALL_SETTINGS:
        assert s.field in CONFIG_LIMITS, s.field
        low, high = CONFIG_LIMITS[s.field]
        assert s.minimum / s.scale == pytest.approx(low), s.field
        assert s.maximum / s.scale == pytest.approx(high), s.field
        assert s.minimum <= display_value(Config(), s) <= s.maximum, s.field


def test_mode_and_pinned_network_are_validated(tmp_path):
    defaults = Config()
    assert defaults.mode == "automatic" and defaults.pinned_network == ""
    assert MODES == ("automatic", "confirm", "manual")
    for mode in MODES:
        assert load_config(_write(tmp_path, {"mode": mode})).mode == mode
    assert load_config(_write(tmp_path, {"mode": "turbo"})).mode == "automatic"
    assert load_config(_write(tmp_path, {"mode": 2})).mode == "automatic"
    assert load_config(_write(tmp_path, {"pinned_network": "Home"})).pinned_network == "Home"
    assert load_config(_write(tmp_path, {"pinned_network": "x" * 256})).pinned_network == "x" * 256
    assert load_config(_write(tmp_path, {"pinned_network": "x" * 257})).pinned_network == ""
    assert load_config(_write(tmp_path, {"pinned_network": "Home\nEvil"})).pinned_network == ""
    assert load_config(_write(tmp_path, {"pinned_network": ["Home"]})).pinned_network == ""


def test_mode_and_pin_round_trip_through_save_config(tmp_path):
    path = tmp_path / "nested" / "config.json"
    path.parent.mkdir()
    cfg = Config(mode="confirm", pinned_network="Home", paused=True)
    save_config(cfg, path)
    loaded = load_config(path)
    assert loaded.mode == "confirm" and loaded.pinned_network == "Home"
    assert loaded.paused is True
