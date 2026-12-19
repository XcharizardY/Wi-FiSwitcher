"""Turns probe results and signal strength into one 0-100 score."""
from __future__ import annotations

import math
from collections.abc import Iterable

from .probe import ProbeResult


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def signal_factor(signal: int | None) -> float:
    """Penalty for weak signals, shared by saved-network and fresh-probe scores."""
    return 0.85 if signal is None else 0.7 + 0.3 * _clamp(signal / 100)


def recent_score(quality: float, signal: int | None) -> float:
    """Fresh probe quality adjusted for signal strength, on the same scale as network_score."""
    return round(quality * signal_factor(signal), 2)


def sample_quality(r: ProbeResult) -> float:
    if not r.ok or r.captive or r.latency_ms is None:
        return 0.0
    latency = _clamp(1 - (r.latency_ms - 20) / 280)
    jitter = _clamp(1 - (r.jitter_ms or 0) / 50)
    loss = _clamp(1 - r.loss * 5)
    speed = 0.5 if r.speed_mbps is None else _clamp(math.log10(r.speed_mbps + 1) / 2)
    return 100 * (0.35 * latency + 0.20 * jitter + 0.30 * loss + 0.15 * speed)


def network_score(results: Iterable[ProbeResult], signal: int | None, now: float,
                  half_life_s: float = 86400) -> float | None:
    """Recency-weighted quality times a signal factor. None means never tested."""
    results = list(results)
    if not results:
        return None
    latest = max(results, key=lambda r: r.ts)
    if not latest.ok or latest.captive:
        return 0.0
    num = den = 0.0
    for r in results:
        weight = 0.5 ** (max(0.0, now - r.ts) / half_life_s)
        num += weight * sample_quality(r)
        den += weight
    history = num / den if den else 0.0
    return round(history * signal_factor(signal), 2)
