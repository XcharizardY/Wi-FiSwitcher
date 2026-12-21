from __future__ import annotations

import json
import platform
import re
import sys
import time
from pathlib import Path

_GENERIC_MAC = re.compile(r"\b(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b")
_WIN_USER_PATH = re.compile(r"(?i)\b([a-z]:[\\/]users[\\/])([^\\/\s\"']+)")
_UNIX_USER_PATH = re.compile(r"(?i)(/(?:home|users)/)([^/\s\"']+)")
_TOKEN = re.compile(r"\x00wf(\d+)\x00")

_CURRENT_FIELDS = (
    "state", "ssid", "profile", "bssid", "signal", "band", "channel", "rssi_dbm",
    "quality", "score", "latency_ms", "loss", "captive", "rx_rate_mbps", "tx_rate_mbps",
    "width_mhz", "phy", "max_rate_mbps", "vendor", "model", "features",
    "channel_utilization", "station_count", "bssid_congestion", "note",
)
_PROFILE_FIELDS = ("name", "ssid", "auth", "secure", "connection_mode")
_VISIBLE_FIELDS = ("ssid", "auth", "encryption", "signal")
_BSS_FIELDS = (
    "bssid", "signal", "channel", "band", "rssi_dbm", "width_mhz", "phy", "max_rate_mbps",
    "vendor", "model", "features", "channel_utilization", "station_count",
    "bssid_congestion", "measured_quality", "measured_at", "measured_ok",
)
_RESULT_FIELDS = ("ts", "network", "bssid", "signal", "ok", "latency_ms", "jitter_ms", "loss",
                  "speed_mbps", "captive", "error")
_SWITCH_FIELDS = ("ts", "kind", "from", "to", "from_bssid", "to_bssid", "old_score",
                  "new_quality", "why")
_RECOMMENDATION_FIELDS = ("id", "profile", "ssid", "from", "score", "current_score",
                          "emergency", "reason", "mode", "ts", "created_ts")
_PENDING_FIELDS = ("from", "to")
_CANDIDATE_FIELDS = ("profile", "ssid", "score", "status")
_DECISION_FIELDS = (
    "mode", "emergency", "current_profile", "current_score", "required_score", "bad_streak",
    "bad_checks_needed", "cooldown_left_s", "manual_grace_left_s", "in_grace", "block",
    "pinned", "paused", "pause_remaining_s", "decision", "target", "will_switch", "outcome",
    "note", "settling", "candidates", "pending_return",
)
_ENGINE_FIELDS = ("bad_streak", "cooldown_left_s", "last_switch", "undo_available")


def _pick(data, fields) -> dict:
    if not isinstance(data, dict):
        return {}
    return {key: data[key] for key in fields if key in data}


def _pick_list(rows, fields, limit: int = 25) -> list[dict]:
    if not isinstance(rows, list):
        return []
    return [_pick(row, fields) for row in rows[:limit] if isinstance(row, dict)]


def _snapshot_report(snapshot: dict) -> dict:
    status = _pick(snapshot.get("status"), _CURRENT_FIELDS)
    engine = snapshot.get("engine") if isinstance(snapshot.get("engine"), dict) else {}
    engine_view = _pick(engine, _ENGINE_FIELDS)
    if "last_switch_event" in engine:
        engine_view["last_switch_event"] = _pick(engine["last_switch_event"], _SWITCH_FIELDS)
    profiles = [_pick(p, _PROFILE_FIELDS) for p in snapshot.get("profiles") or []
                if isinstance(p, dict)]
    visible = []
    for net in snapshot.get("visible") or []:
        if not isinstance(net, dict):
            continue
        entry = _pick(net, _VISIBLE_FIELDS)
        entry["bsses"] = [_pick(b, _BSS_FIELDS) for b in net.get("bsses") or []
                          if isinstance(b, dict)]
        visible.append(entry)
    decision = _pick(snapshot.get("decision"), _DECISION_FIELDS)
    if "candidates" in decision:
        decision["candidates"] = [_pick(row, _CANDIDATE_FIELDS)
                                  for row in decision.get("candidates") or []
                                  if isinstance(row, dict)]
    if "pending_return" in decision:
        decision["pending_return"] = _pick(decision["pending_return"], _PENDING_FIELDS)
    recommendation = _pick(snapshot.get("recommendation"), _RECOMMENDATION_FIELDS)
    pending = _pick(snapshot.get("pending_return"), _PENDING_FIELDS)
    counts = snapshot.get("counts")
    if isinstance(counts, dict):
        counts = {"results": int(counts.get("results", 0)), "switches": int(counts.get("switches", 0))}
    else:
        counts = None
    return {
        "redacted": True,
        "generated_at": time.time(),
        "environment": _environment(),
        "backend": snapshot.get("backend"),
        "mode": snapshot.get("mode"),
        "paused": snapshot.get("paused"),
        "any_pause": snapshot.get("any_pause"),
        "pause_remaining_s": snapshot.get("pause_remaining_s"),
        "pinned_network": snapshot.get("pinned_network"),
        "counts": counts,
        "current": status,
        "engine": engine_view,
        "decision": decision,
        "recommendation": recommendation,
        "pending_return": pending,
        "settle_remaining_s": snapshot.get("settle_remaining_s"),
        "manual_grace_remaining_s": snapshot.get("manual_grace_remaining_s"),
        "profiles": profiles,
        "visible_networks": visible,
        "recent_switches": _pick_list(snapshot.get("switches") or snapshot.get("recent_switches"),
                                      _SWITCH_FIELDS),
        "recent_probe_results": _pick_list(
            snapshot.get("history") or snapshot.get("recent_probe_results"), _RESULT_FIELDS),
    }


def _add(values: set[str], value) -> None:
    if isinstance(value, str):
        text = value.strip()
        if text:
            values.add(text)


def _identifier_sets(report: dict) -> tuple[set[str], set[str]]:
    names: set[str] = set()
    macs: set[str] = set()
    current = report.get("current") or {}
    for key in ("ssid", "profile"):
        _add(names, current.get(key))
    _add(macs, current.get("bssid"))
    _add(names, report.get("pinned_network"))
    for p in report.get("profiles") or []:
        if isinstance(p, dict):
            _add(names, p.get("name"))
            _add(names, p.get("ssid"))
    visible = report.get("visible_networks")
    if visible is None:
        visible = report.get("visible") or []
    for net in visible:
        if not isinstance(net, dict):
            continue
        _add(names, net.get("ssid"))
        for bss in net.get("bsses") or []:
            if isinstance(bss, dict):
                _add(macs, bss.get("bssid"))
    history = report.get("recent_probe_results")
    if history is None:
        history = report.get("history") or []
    for row in history:
        if isinstance(row, dict):
            _add(names, row.get("network"))
            _add(macs, row.get("bssid"))
    switches = report.get("recent_switches")
    if switches is None:
        switches = report.get("switches") or []
    for event in switches:
        if isinstance(event, dict):
            for key in ("from", "to"):
                _add(names, event.get(key))
            for key in ("from_bssid", "to_bssid"):
                _add(macs, event.get(key))
    rec = report.get("recommendation") or {}
    if isinstance(rec, dict):
        for key in ("profile", "ssid", "from"):
            _add(names, rec.get(key))
    decision = report.get("decision") or {}
    if isinstance(decision, dict):
        _add(names, decision.get("current_profile"))
        _add(names, decision.get("target"))
        for row in decision.get("candidates") or []:
            if isinstance(row, dict):
                _add(names, row.get("profile"))
                _add(names, row.get("ssid"))
        nested_pending = decision.get("pending_return")
        if isinstance(nested_pending, dict):
            for key in ("from", "to"):
                _add(names, nested_pending.get(key))
    engine = report.get("engine") or {}
    if isinstance(engine, dict):
        event = engine.get("last_switch_event")
        if isinstance(event, dict):
            for key in ("from", "to"):
                _add(names, event.get(key))
            for key in ("from_bssid", "to_bssid"):
                _add(macs, event.get(key))
    pending = report.get("pending_return") or {}
    if isinstance(pending, dict):
        for key in ("from", "to"):
            _add(names, pending.get(key))
    return names, macs


def _literal_replacement(literals: dict[str, str], stash):
    if literals:
        parts, labels = [], {}
        for i, literal in enumerate(sorted(literals, key=lambda v: (-len(v), v.lower()))):
            piece = re.escape(literal)
            if literal[0].isalnum():
                piece = r"(?<![A-Za-z0-9])" + piece
            if literal[-1].isalnum():
                piece += r"(?![A-Za-z0-9])"
            group = f"lit{i}"
            parts.append(f"(?P<{group}>{piece})")
            labels[group] = literals[literal]
        pattern = re.compile("|".join(parts), re.IGNORECASE)

        def replace(match: re.Match) -> str:
            return stash(labels[match.lastgroup])

        return pattern, replace
    return None, None


def _redact_string(text: str, name_map: dict[str, str], mac_map: dict[str, str],
                   home: str) -> str:
    if not text:
        return text
    tokens: list[str] = []

    def stash(label: str) -> str:
        tokens.append(label)
        return f"\x00wf{len(tokens) - 1}\x00"

    if home and len(home) > 2:
        for variant in sorted({home, home.replace("\\", "/")}, key=len, reverse=True):
            if variant:
                text = re.sub(re.escape(variant), lambda _m: stash("<redacted-home>"), text,
                              flags=re.IGNORECASE)
    text = _WIN_USER_PATH.sub(lambda m: stash(m.group(1)) + stash("<redacted-user>"), text)
    text = _UNIX_USER_PATH.sub(lambda m: stash(m.group(1)) + stash("<redacted-user>"), text)
    pattern, replace = _literal_replacement(mac_map, stash)
    if pattern is not None:
        text = pattern.sub(replace, text)
    text = _GENERIC_MAC.sub(lambda _m: stash("<redacted-mac>"), text)
    pattern, replace = _literal_replacement(name_map, stash)
    if pattern is not None:
        text = pattern.sub(replace, text)
    if tokens:
        def restore(match: re.Match) -> str:
            index = int(match.group(1))
            return tokens[index] if index < len(tokens) else match.group(0)

        text = _TOKEN.sub(restore, text)
    return text


def _redact(value, name_map: dict[str, str], mac_map: dict[str, str], home: str):
    if isinstance(value, str):
        return _redact_string(value, name_map, mac_map, home)
    if isinstance(value, dict):
        return {key: _redact(item, name_map, mac_map, home) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(item, name_map, mac_map, home) for item in value]
    return value


def _environment() -> dict:
    return {
        "platform": sys.platform,
        "platform_release": platform.release(),
        "python": platform.python_version(),
        "frozen": bool(getattr(sys, "frozen", False)),
    }


def build_diagnostics(snapshot: dict, *, include_identifiers: bool = False) -> dict:
    report = _snapshot_report(snapshot or {})
    if include_identifiers:
        report["redacted"] = False
        return report
    names, macs = _identifier_sets(report)
    name_map = {name: f"<redacted-name-{i}>"
                for i, name in enumerate(sorted(names, key=lambda v: (v.lower(), v), reverse=False))}
    mac_map = {mac: f"<redacted-bssid-{i}>"
               for i, mac in enumerate(sorted(macs, key=lambda v: (v.lower(), v)))}
    try:
        home = str(Path.home())
    except Exception:
        home = ""
    return _redact(report, name_map, mac_map, home)


def format_diagnostics(report: dict) -> str:
    return json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, default=str)
