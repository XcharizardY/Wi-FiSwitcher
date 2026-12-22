"""Same-SSID access-point (BSSID) steering."""
from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from .config import Config
from .wlan import CurrentConnection, VisibleNetwork, weaker_security

_BAND_RANK = {"5 GHz": 0, "6 GHz": 0, "2.4 GHz": 1}


@dataclass(frozen=True)
class SteerTarget:
    bssid: str
    signal: int
    band: str = ""
    channel: str = ""
    congestion: int = 0
    quality: float | None = None
    utilization: int | None = None
    station_count: int | None = None
    evidence: str = ""


def channel_congestion(visible: list[VisibleNetwork]) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    for net in visible:
        for bss in net.bsses:
            if bss.channel:
                key = (bss.band, bss.channel)
                counts[key] = counts.get(key, 0) + 1
    return counts


def _evidence(quality: float | None, current_quality: float | None, utilization: int | None,
              stations: int | None) -> str:
    parts: list[str] = []
    if quality is not None:
        text = f"measured quality {quality:.0f}"
        if current_quality is not None:
            text += f" vs {current_quality:.0f}"
        parts.append(text)
    if utilization is not None:
        parts.append(f"advertised utilization {utilization}%")
    if stations is not None:
        parts.append(f"stations {stations}")
    return "; ".join(parts)


def steer_target(current: CurrentConnection, visible: list[VisibleNetwork], cfg: Config,
                 exclude: Collection[str] = (), *,
                 bss_quality: Mapping[str, float | None] | None = None,
                 current_quality: float | None = None,
                 failed: Collection[str] = ()) -> SteerTarget | None:
    if not cfg.steer_same_ssid or current.signal is None:
        return None
    here = (current.bssid or "").strip().lower()
    if not here:
        return None
    excluded = {str(b).strip().lower() for b in exclude}
    failed_set = {str(b).strip().lower() for b in failed}
    quality_map = {str(k).strip().lower(): v for k, v in (bss_quality or {}).items()}
    if current_quality is None:
        current_quality = quality_map.get(here)
    counts = channel_congestion(visible)
    expected_auth = (current.auth or "").strip()
    if not expected_auth:
        expected_auth = next((net.auth for net in visible
                              if net.ssid == current.ssid and net.auth), "")
    best_key: (tuple[tuple[int, float], tuple[int, int], tuple[int, int], int, int, int, int, str]
               | None) = None
    best: SteerTarget | None = None
    for net in visible:
        if net.ssid != current.ssid:
            continue
        for bss in net.bsses:
            bssid = (bss.bssid or "").strip().lower()
            if not bssid or bssid == here or bssid in excluded or bssid in failed_set:
                continue
            if bss.signal is None:
                continue
            if weaker_security(expected_auth, bss.auth):
                continue
            if int(bss.signal) - int(current.signal) < cfg.steer_signal_gap:
                continue
            quality = quality_map.get(bssid)
            if quality is not None and quality <= 0:
                continue
            if quality is not None and current_quality is not None and quality < current_quality:
                continue
            congestion = counts.get((bss.band, bss.channel), 0) if bss.channel else 0
            target = SteerTarget(
                bssid, int(bss.signal), bss.band, bss.channel, congestion,
                quality=quality, utilization=bss.channel_utilization,
                station_count=bss.station_count,
                evidence=_evidence(quality, current_quality, bss.channel_utilization,
                                   bss.station_count),
            )
            quality_rank = (0, -quality) if quality is not None else (1, 0.0)
            util_rank = (0, bss.channel_utilization) if bss.channel_utilization is not None else (1, 0)
            station_rank = (0, bss.station_count) if bss.station_count is not None else (1, 0)
            key = (quality_rank, util_rank, station_rank, _BAND_RANK.get(bss.band, 2),
                   0 if bss.channel else 1, congestion, -target.signal, bssid)
            if best_key is None or key < best_key:
                best_key, best = key, target
    return best
