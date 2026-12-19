import subprocess

from wifipicker import conditions
from wifipicker.conditions import (COST_FIXED, COST_UNKNOWN, COST_UNRESTRICTED, COST_VARIABLE,
                                   SystemConditions, is_metered, parse_cost_output,
                                   query_connection_cost, read_battery)
from wifipicker.config import Config


def test_parse_cost_output_reads_last_matching_line():
    assert parse_cost_output("2,0,0\r\n") == (2, False, False)
    assert parse_cost_output("noise\nnone\n") is None
    assert parse_cost_output("1,0,0\n3,1,1\n") == (3, True, True)
    assert parse_cost_output("") is None
    assert parse_cost_output("garbage") is None
    assert parse_cost_output("\ufeff2,1,0") == (2, True, False)


def test_is_metered_maps_windows_cost_types():
    assert is_metered(COST_FIXED, False, False) is True
    assert is_metered(COST_VARIABLE, False, False) is True
    assert is_metered(COST_UNRESTRICTED, False, False) is False
    assert is_metered(COST_UNRESTRICTED, True, False) is True
    assert is_metered(COST_UNKNOWN, False, True) is True
    assert is_metered(COST_UNKNOWN, False, False) is None
    assert is_metered(99, False, False) is None


def test_metered_is_cached_per_connection_and_refreshes_on_ttl_or_invalidate():
    calls = []

    def cost():
        calls.append(1)
        return COST_FIXED, False, False

    c = SystemConditions(Config(), cost_query=cost, battery_query=lambda: None)
    assert c.pause_reason(1000.0, "Wi-Fi|Home|aa") == "metered connection"
    assert c.pause_reason(1044.0, "Wi-Fi|Home|aa") == "metered connection"
    assert len(calls) == 1
    assert c.pause_reason(1044.0, "Wi-Fi|Office|bb") == "metered connection"
    assert len(calls) == 2
    assert c.pause_reason(1044.0 + conditions.COST_REFRESH_S, "Wi-Fi|Office|bb") == "metered connection"
    assert len(calls) == 3
    c.invalidate()
    assert c.pause_reason(1400.0, "Wi-Fi|Office|bb") == "metered connection"
    assert len(calls) == 4
    c.pause_reason(5000.0, "k")
    c.pause_reason(100.0, "k")  # clock moved backwards: refresh instead of trusting the future
    assert len(calls) == 6


def test_unrestricted_and_unknown_cost_fail_open():
    c = SystemConditions(Config(), cost_query=lambda: (COST_UNRESTRICTED, False, False),
                         battery_query=lambda: None)
    assert c.pause_reason(1000.0, "k") is None
    calls = []
    c = SystemConditions(Config(), cost_query=lambda: calls.append(1) or None,
                         battery_query=lambda: None)
    assert c.pause_reason(1000.0, "k") is None
    assert c.pause_reason(1045.0, "k") is None  # cached failure: no PowerShell retry every probe
    assert len(calls) == 1


def test_metered_rule_can_be_disabled_without_querying_cost():
    calls = []
    cfg = Config(avoid_metered_data=False)
    c = SystemConditions(cfg, cost_query=lambda: calls.append(1) or (COST_FIXED, False, False),
                         battery_query=lambda: None)
    assert c.pause_reason(1000.0, "k") is None and calls == []
    cfg.avoid_metered_data = True
    assert c.pause_reason(1000.0, "k") == "metered connection" and calls == [1]


def test_low_battery_pauses_only_when_unplugged_at_or_below_threshold():
    state = [(True, 20)]
    c = SystemConditions(Config(battery_pause_pct=20), cost_query=lambda: (COST_UNRESTRICTED, False, False),
                         battery_query=lambda: state[0])
    assert c.pause_reason(1000.0, "k") == "battery 20%"
    state[0] = (True, 21)
    assert c.pause_reason(1000.0, "k") is None
    state[0] = (False, 5)  # plugged in
    assert c.pause_reason(1000.0, "k") is None
    state[0] = (True, None)
    assert c.pause_reason(1000.0, "k") is None


def test_battery_threshold_zero_disables_the_rule():
    calls = []
    c = SystemConditions(Config(battery_pause_pct=0), cost_query=lambda: (COST_UNRESTRICTED, False, False),
                         battery_query=lambda: calls.append(1) or (True, 1))
    assert c.pause_reason(1000.0, "k") is None and calls == []


def test_metered_takes_priority_and_unknown_cost_still_checks_battery():
    c = SystemConditions(Config(battery_pause_pct=20), cost_query=lambda: (COST_FIXED, False, False),
                         battery_query=lambda: (True, 10))
    assert c.pause_reason(1000.0, "k") == "metered connection"
    c = SystemConditions(Config(battery_pause_pct=20), cost_query=lambda: None, battery_query=lambda: (True, 10))
    assert c.pause_reason(1000.0, "k") == "battery 10%"


class _Battery:
    def __init__(self, plugged, percent):
        self.power_plugged, self.percent = plugged, percent


def test_read_battery_handles_missing_battery_and_errors(monkeypatch):
    import psutil

    def raise_error():
        raise OSError("no battery")

    monkeypatch.setattr(psutil, "sensors_battery", lambda: None)
    assert read_battery() is None
    monkeypatch.setattr(psutil, "sensors_battery", raise_error)
    assert read_battery() is None
    monkeypatch.setattr(psutil, "sensors_battery", lambda: _Battery(False, 14.6))
    assert read_battery() == (True, 15)
    monkeypatch.setattr(psutil, "sensors_battery", lambda: _Battery(True, 80))
    assert read_battery() == (False, 80)


class _Proc:
    def __init__(self, returncode, stdout):
        self.returncode, self.stdout = returncode, stdout


def test_query_connection_cost_parses_output_and_fails_open(monkeypatch):
    seen = []

    def fake_run(args, **kwargs):
        seen.append((args, kwargs))
        return _Proc(0, b"2,0,0\r\n")

    monkeypatch.setattr(conditions.subprocess, "run", fake_run)
    assert query_connection_cost() == (2, False, False)
    args, kwargs = seen[0]
    assert args[:4] == ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand"]
    assert kwargs["shell"] is False and kwargs["capture_output"] is True

    monkeypatch.setattr(conditions.subprocess, "run", lambda *a, **k: _Proc(1, b""))
    assert query_connection_cost() is None
    monkeypatch.setattr(conditions.subprocess, "run", lambda *a, **k: _Proc(0, b"none\r\n"))
    assert query_connection_cost() is None

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("powershell", 8)

    monkeypatch.setattr(conditions.subprocess, "run", timeout)
    assert query_connection_cost() is None

    def missing(*args, **kwargs):
        raise FileNotFoundError("powershell")

    monkeypatch.setattr(conditions.subprocess, "run", missing)
    assert query_connection_cost() is None
