"""Same-SSID access-point (BSSID) steering.

On mesh or multi-access-point networks Windows can stay on a weak access point
while a much stronger one of the same SSID is visible. This module picks that
target; the scheduler decides when reconnecting to it is safe.
"""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from .config import Config
from .wlan import CurrentConnection, VisibleNetwork

_BAND_RANK = {"5 GHz": 0, "6 GHz": 0, "2.4 GHz": 1}


@dataclass(frozen=True)
class SteerTarget:
    bssid: str
    signal: int
    band: str = ""
    channel: str = ""
    congestion: int = 0


def channel_congestion(visible: list[VisibleNetwork]) -> dict[tuple[str, str], int]:
    """Count visible BSSIDs per (band, channel) so crowded channels can be avoided."""
    counts: dict[tuple[str, str], int] = {}
    for net in visible:
        for bss in net.bsses:
            if bss.channel:
                key = (bss.band, bss.channel)
                counts[key] = counts.get(key, 0) + 1
    return counts


def steer_target(current: CurrentConnection, visible: list[VisibleNetwork], cfg: Config,
                 exclude: Collection[str] = ()) -> SteerTarget | None:
    """Best stronger access point of the same SSID, or None when steering should not happen.

    A candidate must be another BSSID of the current SSID and at least
    ``steer_signal_gap`` stronger than the current signal. Ties prefer 5/6 GHz over
    2.4 GHz, then a less-congested channel, then the stronger signal, then BSSID order.
    """
    if not cfg.steer_same_ssid or current.signal is None:
        return None
    here = (current.bssid or "").strip().lower()
    if not here:
        return None
    excluded = {b.lower() for b in exclude}
    counts = channel_congestion(visible)
    best_key: tuple | None = None
    best: SteerTarget | None = None
    for net in visible:
        if net.ssid != current.ssid:
            continue
        for bss in net.bsses:
            bssid = (bss.bssid or "").strip().lower()
            if not bssid or bssid == here or bssid in excluded or bss.signal is None:
                continue
            if int(bss.signal) - int(current.signal) < cfg.steer_signal_gap:
                continue
            congestion = counts.get((bss.band, bss.channel), 0) if bss.channel else 0
            target = SteerTarget(bssid, int(bss.signal), bss.band, bss.channel, congestion)
            key = (_BAND_RANK.get(bss.band, 2), 0 if bss.channel else 1, congestion,
                   -target.signal, bssid)
            if best_key is None or key < best_key:
                best_key, best = key, target
    return best
