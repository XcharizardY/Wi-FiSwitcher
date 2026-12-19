from wifipicker import onboarding
from wifipicker.config import Config, load_config
from wifipicker.onboarding import WelcomeDialog, first_run_pending, mark_setup_done


def test_setup_marker_helpers(tmp_path):
    assert first_run_pending(tmp_path) is True
    mark_setup_done(tmp_path)
    assert first_run_pending(tmp_path) is False
    mark_setup_done(tmp_path)  # idempotent
    assert first_run_pending(tmp_path) is False


def _fake_autostart(monkeypatch, supported: bool, enabled: bool = False):
    calls = []
    monkeypatch.setattr(onboarding.autostart, "supported", lambda: supported)
    monkeypatch.setattr(onboarding.autostart, "is_enabled", lambda: enabled)
    monkeypatch.setattr(onboarding.autostart, "set_enabled", calls.append)
    return calls


def test_welcome_apply_enables_autostart_saves_config_and_marks_done(tmp_path, qapp, monkeypatch):
    calls = _fake_autostart(monkeypatch, supported=True, enabled=False)
    cfg_path = tmp_path / "config.json"
    cfg = Config(probe_interval_s=30)
    dialog = WelcomeDialog(cfg, cfg_path, tmp_path)
    assert dialog.autostart.isEnabled() and dialog.autostart.isChecked()
    dialog.apply()
    assert calls == [True]
    assert load_config(cfg_path).probe_interval_s == 30
    assert first_run_pending(tmp_path) is False


def test_welcome_apply_can_disable_existing_autostart(tmp_path, qapp, monkeypatch):
    calls = _fake_autostart(monkeypatch, supported=True, enabled=True)
    dialog = WelcomeDialog(Config(), tmp_path / "config.json", tmp_path)
    assert dialog.autostart.isChecked()
    dialog.autostart.setChecked(False)
    dialog.apply()
    assert calls == [False]


def test_welcome_without_built_exe_disables_autostart_checkbox(tmp_path, qapp, monkeypatch):
    calls = _fake_autostart(monkeypatch, supported=False)
    cfg_path = tmp_path / "config.json"
    dialog = WelcomeDialog(Config(), cfg_path, tmp_path)
    assert not dialog.autostart.isEnabled()
    assert not dialog.autostart.isChecked()
    dialog.apply()
    assert calls == []
    assert cfg_path.exists()
    assert first_run_pending(tmp_path) is False


def test_closing_welcome_marks_setup_done(tmp_path, qapp, monkeypatch):
    _fake_autostart(monkeypatch, supported=False)
    dialog = WelcomeDialog(Config(), tmp_path / "config.json", tmp_path)
    dialog.show()
    dialog.close()  # same as clicking the window's X button
    qapp.processEvents()
    assert first_run_pending(tmp_path) is False
