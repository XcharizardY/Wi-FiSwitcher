from wifipicker.config import Config
from wifipicker.settings import ALL_SETTINGS, SECTIONS, apply_values, display_value


def test_every_setting_maps_to_config_field():
    cfg = Config()
    for s in ALL_SETTINGS:
        assert hasattr(cfg, s.field), s.field
        assert s.minimum <= display_value(cfg, s) <= s.maximum, s.field


def test_round_trip_with_units_and_clamping():
    cfg = Config()
    apply_values(cfg, {"cooldown_s": 20, "switch_margin": 50, "probe_interval_s": 5})
    assert cfg.cooldown_s == 1200
    assert abs(cfg.switch_margin - 0.5) < 1e-9
    assert cfg.probe_interval_s == 15  # clamped to minimum
    assert isinstance(cfg.cooldown_s, int)


def test_manual_grace_setting_is_in_minutes_and_clamped():
    cfg = Config()
    s = next(s for s in ALL_SETTINGS if s.field == "manual_grace_s")
    assert (s.unit, s.minimum, s.maximum) == ("min", 0, 360)
    assert display_value(cfg, s) == 30
    apply_values(cfg, {"manual_grace_s": 45})
    assert cfg.manual_grace_s == 2700 and display_value(cfg, s) == 45
    apply_values(cfg, {"manual_grace_s": 999})
    assert cfg.manual_grace_s == 21600
    apply_values(cfg, {"manual_grace_s": -5})
    assert cfg.manual_grace_s == 0


def test_battery_pause_setting_is_in_percent_and_clamped():
    cfg = Config()
    s = next(s for s in ALL_SETTINGS if s.field == "battery_pause_pct")
    assert (s.unit, s.minimum, s.maximum) == ("%", 0, 100)
    assert display_value(cfg, s) == 20
    apply_values(cfg, {"battery_pause_pct": 35})
    assert cfg.battery_pause_pct == 35
    apply_values(cfg, {"battery_pause_pct": 999})
    assert cfg.battery_pause_pct == 100
    apply_values(cfg, {"battery_pause_pct": -5})
    assert cfg.battery_pause_pct == 0


def test_access_point_settings_section_and_scaling():
    items = dict(SECTIONS)["Access points"]
    assert [s.field for s in items] == ["steer_signal_gap", "steer_checks_in_row", "steer_cooldown_s"]
    gap, checks, cooldown = items
    assert (gap.unit, gap.minimum, gap.maximum) == ("%", 5, 80)
    assert (checks.unit, checks.minimum, checks.maximum) == ("checks", 1, 10)
    assert (cooldown.unit, cooldown.minimum, cooldown.maximum) == ("min", 1, 1440)
    cfg = Config()
    assert display_value(cfg, gap) == 20 and display_value(cfg, checks) == 2
    assert display_value(cfg, cooldown) == 10
    apply_values(cfg, {"steer_signal_gap": 999, "steer_checks_in_row": 0, "steer_cooldown_s": 15})
    assert cfg.steer_signal_gap == 80 and cfg.steer_checks_in_row == 1 and cfg.steer_cooldown_s == 900


def test_settings_dialog_round_trips_access_point_settings(qapp):
    from wifipicker.settings_dialog import SettingsDialog

    cfg = Config()
    dialog = SettingsDialog(cfg, "wlanapi")
    assert dialog.scroll.widget() is dialog.panel
    assert dialog.steer_same_ssid.isChecked()
    assert dialog._inputs["steer_signal_gap"].value() == 20
    assert dialog._inputs["steer_checks_in_row"].value() == 2
    assert dialog._inputs["steer_cooldown_s"].value() == 10
    dialog.steer_same_ssid.setChecked(False)
    dialog._inputs["steer_signal_gap"].setValue(25)
    dialog._inputs["steer_checks_in_row"].setValue(3)
    dialog._inputs["steer_cooldown_s"].setValue(15)
    dialog.apply(cfg)
    assert cfg.steer_same_ssid is False and cfg.steer_signal_gap == 25
    assert cfg.steer_checks_in_row == 3 and cfg.steer_cooldown_s == 900
    dialog.steer_same_ssid.setChecked(True)
    dialog._inputs["steer_signal_gap"].setValue(30)
    dialog._inputs["steer_checks_in_row"].setValue(4)
    dialog._inputs["steer_cooldown_s"].setValue(20)
    dialog.restore_defaults()
    assert dialog.steer_same_ssid.isChecked()
    assert dialog._inputs["steer_signal_gap"].value() == 20
    assert dialog._inputs["steer_checks_in_row"].value() == 2
    assert dialog._inputs["steer_cooldown_s"].value() == 10


def test_settings_dialog_round_trips_metered_and_battery_settings(qapp):
    from wifipicker.settings_dialog import SettingsDialog

    cfg = Config()
    dialog = SettingsDialog(cfg, "wlanapi")
    assert dialog.avoid_metered.isChecked()
    assert dialog._inputs["battery_pause_pct"].value() == 20
    dialog.avoid_metered.setChecked(False)
    dialog._inputs["battery_pause_pct"].setValue(15)
    dialog.apply(cfg)
    assert cfg.avoid_metered_data is False and cfg.battery_pause_pct == 15
    dialog.restore_defaults()
    assert dialog.avoid_metered.isChecked()
    assert dialog._inputs["battery_pause_pct"].value() == 20


def test_settings_panel_applies_and_restores_all_fields_with_accessibility(qapp, monkeypatch):
    from PyQt6.QtWidgets import QLabel

    from wifipicker import autostart as autostart_module
    from wifipicker.settings_dialog import SettingsPanel

    calls = []
    monkeypatch.setattr(autostart_module, "is_enabled", lambda: True)
    monkeypatch.setattr(autostart_module, "supported", lambda: True)
    monkeypatch.setattr(autostart_module, "set_enabled", lambda enabled: calls.append(enabled))

    cfg = Config()
    panel = SettingsPanel(cfg, "wlanapi")
    labels = [label.text() for label in panel.findChildren(QLabel)]
    assert "Wi-Fi access: Windows Native Wifi API" in labels
    assert panel.autostart.isEnabled() and panel.autostart.isChecked()
    assert panel.avoid_metered.isChecked() and panel.steer_same_ssid.isChecked()
    assert panel.notify.isChecked() and panel.undo_window.value() == cfg.undo_window_s
    assert all(spin.accessibleName() for spin in panel._inputs.values())
    assert panel.avoid_metered.accessibleName() and panel.steer_same_ssid.accessibleName()
    assert panel.notify.accessibleName() and panel.undo_window.accessibleName()
    assert panel.autostart.accessibleName()
    assert panel.avoid_metered.toolTip() and panel.steer_same_ssid.toolTip()
    assert panel._inputs["probe_interval_s"].accessibleName() == "Check connection every"

    panel.avoid_metered.setChecked(False)
    panel.steer_same_ssid.setChecked(False)
    panel.notify.setChecked(False)
    panel.undo_window.setValue(15)
    panel._inputs["probe_interval_s"].setValue(45)
    panel.autostart.setChecked(False)
    assert cfg.avoid_metered_data is True and cfg.notify_switches is True
    panel.apply(cfg)
    assert cfg.avoid_metered_data is False and cfg.steer_same_ssid is False
    assert cfg.notify_switches is False and cfg.undo_window_s == 15
    assert cfg.probe_interval_s == 45
    assert calls == [False]

    defaults = Config()
    panel.restore_defaults()
    assert panel._inputs["probe_interval_s"].value() == defaults.probe_interval_s
    assert panel.avoid_metered.isChecked() == defaults.avoid_metered_data
    assert panel.steer_same_ssid.isChecked() == defaults.steer_same_ssid
    assert panel.notify.isChecked() == defaults.notify_switches
    assert panel.undo_window.value() == defaults.undo_window_s
    assert panel.autostart.isChecked() is False
    panel.apply(cfg)
    assert cfg.probe_interval_s == defaults.probe_interval_s
    assert cfg.notify_switches == defaults.notify_switches


def test_settings_panel_reports_autostart_write_failure_and_keeps_other_settings(
        qapp, monkeypatch):
    from wifipicker import autostart as autostart_module
    from wifipicker.settings_dialog import SettingsDialog

    monkeypatch.setattr(autostart_module, "supported", lambda: True)
    monkeypatch.setattr(autostart_module, "is_enabled", lambda: False)

    def fail(enabled):
        raise OSError("registry denied")

    monkeypatch.setattr(autostart_module, "set_enabled", fail)
    cfg = Config()
    dialog = SettingsDialog(cfg, "wlanapi")
    dialog._inputs["probe_interval_s"].setValue(55)
    warning = dialog.apply(cfg)
    assert cfg.probe_interval_s == 55
    assert warning == "Settings applied, but Windows sign-in startup could not be updated."


def test_settings_panel_disables_autostart_when_unsupported_and_notes_fallback(
        qapp, monkeypatch):
    from PyQt6.QtWidgets import QLabel

    from wifipicker import autostart as autostart_module
    from wifipicker.settings_dialog import SettingsPanel

    calls = []
    monkeypatch.setattr(autostart_module, "is_enabled", lambda: False)
    monkeypatch.setattr(autostart_module, "supported", lambda: False)
    monkeypatch.setattr(autostart_module, "set_enabled", lambda enabled: calls.append(enabled))
    panel = SettingsPanel(Config(), "netsh")
    assert panel.autostart.isEnabled() is False
    assert panel.autostart.isChecked() is False
    assert panel.autostart.toolTip() == "Available in the built WifiPicker.exe"
    assert "Wi-Fi access: netsh (fallback)" in [label.text()
                                                for label in panel.findChildren(QLabel)]
    panel.autostart.setChecked(True)
    panel.apply(Config())
    assert calls == []
