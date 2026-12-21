"""Command-line checks for the build phases and the first-steps tests.

  python -m wifipicker.cli list                 # saved profiles, current connection, visible networks
  python -m wifipicker.cli aps                  # per-access-point signal, band, channel, congestion, rates
  python -m wifipicker.cli probe [--speed]      # one probe of the current network
  python -m wifipicker.cli snapshot             # saved profile order + connection modes
  python -m wifipicker.cli switch-gap NAME   # risk test: switch gap and side effects
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from dataclasses import asdict

from .probe import interface_online, probe
from .scoring import sample_quality
from .steering import channel_congestion
from .wlan import WlanClient, WlanError, find_bss


def longest_gap(samples: list[tuple[float, bool]]) -> float | None:
    """Longest time between successful probes, or None when no probe ever succeeded."""
    worst, last_ok = 0.0, None
    for t, ok in samples:
        if ok:
            if last_ok is not None:
                worst = max(worst, t - last_ok)
            last_ok = t
    if samples and last_ok is not None and not samples[-1][1]:
        worst = max(worst, samples[-1][0] - last_ok)
    return worst if last_ok is not None else None


def _snapshot(wlan: WlanClient, iface: str | None) -> list[dict]:
    return [{"name": p.name, "connection_mode": p.connection_mode} for p in wlan.profiles(iface)]


def _measure(wlan: WlanClient, iface: str, target: str) -> tuple[float | None, bool]:
    samples: list[tuple[float, bool]] = []
    stop = threading.Event()

    def pinger():
        while not stop.is_set():
            # Resolve the adapter on every sample: a fresh association may have a
            # new DHCP lease, and an adapter with no usable address fails closed.
            ok = interface_online(iface, timeout=0.5)
            samples.append((time.perf_counter(), ok))
            time.sleep(0.2)

    t = threading.Thread(target=pinger, daemon=True)
    t.start()
    time.sleep(3)
    connected = wlan.connect(target, iface, timeout=30)
    time.sleep(5)
    stop.set()
    t.join()
    return longest_gap(samples), connected


def cmd_list(wlan: WlanClient, _args) -> int:
    cur = wlan.current()
    print("Current:", json.dumps(asdict(cur) if cur else None, indent=2))
    iface = cur.interface if cur else None
    print("\nSaved profiles (preference order):")
    for p in wlan.profiles(iface):
        print(f"  {p.name!r:30} ssid={p.ssid!r} auth={'/'.join(p.auth)} mode={p.connection_mode} "
              f"{'' if p.secure else '[not WPA2/WPA3]'}")
    print("\nVisible networks:")
    for n in sorted(wlan.visible_networks(iface), key=lambda n: -(n.signal or 0)):
        bss = ", ".join(f"{b.bssid} {b.signal}% ch{b.channel}" for b in n.bsses)
        print(f"  {n.ssid or '<hidden>'!r:30} {n.auth:16} {bss}")
    return 0


def _mbps(value: float | None) -> str:
    return "?" if value is None else f"{value:g} Mbps"


def _ap_metadata(b, frame_notes: bool = False) -> list[str]:
    bits: list[str] = []
    if frame_notes:
        if b.width_mhz is not None:
            bits.append(f"width {b.width_mhz} MHz")
        if b.phy:
            bits.append(b.phy)
        if b.max_rate_mbps is not None:
            bits.append(f"{b.max_rate_mbps:g} Mbps max theoretical rate")
        if b.vendor or b.model:
            bits.append(" ".join(v for v in (b.vendor, b.model) if v))
        if b.features:
            bits.append("features " + "/".join(b.features))
    if b.channel_utilization is not None:
        bits.append(f"advertised channel utilization {b.channel_utilization}%")
    if b.station_count is not None:
        bits.append(f"stations {b.station_count}")
    return bits


def format_aps(wlan: WlanClient) -> list[str]:
    """Per-access-point report: current AP and link rates plus visible/saved BSSIDs."""
    cur = wlan.current()
    iface = cur.interface if cur else None
    profiles = wlan.profiles(iface)
    visible = wlan.visible_networks(iface)
    counts = channel_congestion(visible)
    lines: list[str] = []
    if cur is not None and cur.connected:
        lines.append(f"Current: {cur.profile or cur.ssid} on {cur.interface} "
                     f"(signal {cur.signal if cur.signal is not None else '?'}%)")
        details: list[str] = []
        if cur.bssid:
            details.append(f"AP {cur.bssid}")
        bss = find_bss(cur.bssid, visible)
        if bss is not None:
            if bss.band:
                details.append(bss.band)
            if bss.channel:
                details.append(f"ch {bss.channel}")
            if bss.rssi_dbm is not None:
                details.append(f"{bss.rssi_dbm} dBm")
        if cur.rx_rate_mbps is not None or cur.tx_rate_mbps is not None:
            details.append(f"link rx {_mbps(cur.rx_rate_mbps)}, tx {_mbps(cur.tx_rate_mbps)}")
        else:
            details.append("link rates unavailable")
        if bss is not None:
            details.extend(_ap_metadata(bss, frame_notes=True))
        lines.append("  " + " · ".join(details))
    else:
        lines.append("Current: not connected")
    lines.append("")
    lines.append("Access points (* = connected; congestion = visible BSSIDs on that band/channel; "
                 "advertised channel utilization is reported by the AP, not measured; "
                 "max theoretical rate is the PHY rate set, not a measured speed):")
    saved: dict[str, list[str]] = {}
    for p in profiles:
        saved.setdefault(p.ssid, []).append(p.name)
    current_bssid = (cur.bssid if cur else "").lower()
    for net in sorted(visible, key=lambda n: (-(n.signal or 0), n.ssid)):
        label = net.ssid or "<hidden>"
        names = saved.get(net.ssid, [])
        tag = f"saved: {', '.join(names)}" if names else "not saved"
        lines.append(f"  {label} [{tag}] {net.auth or 'unknown security'}")
        for b in sorted(net.bsses, key=lambda b: (-(b.signal or 0), b.bssid or "")):
            mark = "*" if (b.bssid or "").lower() == current_bssid else " "
            bits = [b.bssid or "<no BSSID>", f"signal {b.signal if b.signal is not None else '?'}%"]
            if b.band:
                bits.append(b.band)
            if b.channel:
                bits.append(f"ch {b.channel}")
                bits.append(f"congestion {counts.get((b.band, b.channel), 0)}")
            if b.rssi_dbm is not None:
                bits.append(f"{b.rssi_dbm} dBm")
            bits.extend(_ap_metadata(b, frame_notes=True))
            lines.append(f"    {mark} " + " · ".join(bits))
    visible_ssids = {n.ssid for n in visible}
    missing = [p.name for p in profiles if p.ssid not in visible_ssids]
    if missing:
        lines.append("  Saved but not visible: " + ", ".join(missing))
    return lines


def cmd_aps(wlan: WlanClient, _args) -> int:
    for line in format_aps(wlan):
        print(line)
    return 0


def cmd_probe(wlan, args) -> int:
    cur = wlan.current()
    if cur is None or not cur.connected:
        print("Not connected to Wi-Fi.")
        return 1
    start = time.perf_counter()
    r = probe(speed_test=args.speed, interface=cur.interface)
    print(json.dumps(asdict(r), indent=2))
    print(f"quality={sample_quality(r):.0f}  took {time.perf_counter() - start:.1f}s")
    return 0


def cmd_snapshot(wlan: WlanClient, _args) -> int:
    print(json.dumps(_snapshot(wlan, None), indent=2))
    return 0


def cmd_switch_gap(wlan: WlanClient, args) -> int:
    cur = wlan.current()
    if not cur or not cur.connected:
        print("Not connected to Wi-Fi.")
        return 1
    iface, origin = cur.interface, cur.profile
    before = _snapshot(wlan, iface)

    def gap_text(value: float | None) -> str:
        return ("unavailable (no successful connectivity probes)" if value is None
                else f"{value:.1f}s")

    gap, ok = _measure(wlan, iface, args.profile)
    print(f"{origin} -> {args.profile}: {'connected' if ok else 'FAILED'}, longest gap {gap_text(gap)}")
    gaps = [gap]
    if not getattr(args, "no_restore", False):
        after_test = wlan.current()
        if after_test is None or not after_test.connected or after_test.profile != origin:
            gap, ok = _measure(wlan, iface, origin)
            print(f"{args.profile} -> {origin}: {'connected' if ok else 'FAILED'}, "
                  f"longest gap {gap_text(gap)} (restore)")
            gaps.append(gap)
    after = _snapshot(wlan, iface)
    order_before, order_after = [p["name"] for p in before], [p["name"] for p in after]
    print("\nProfile order changed:" if order_before != order_after else "\nProfile order unchanged.")
    if order_before != order_after:
        print("  before:", order_before, "\n  after: ", order_after)
    modes_before = {p["name"]: p["connection_mode"] for p in before}
    for p in after:
        if modes_before.get(p["name"]) != p["connection_mode"]:
            print(f"  connection mode of {p['name']!r}: {modes_before.get(p['name'])!r} -> {p['connection_mode']!r}")
    measured = [g for g in gaps if g is not None]
    if not measured:
        print("\nConnectivity probe result unavailable -> cannot judge switch gap")
        return 0
    worst = max(measured)
    verdict = ("fast: idle-only tests are enough" if worst <= 3 else
               "slow: plan on a second adapter" if worst >= 10 else "in between: test more")
    print(f"\nWorst gap {worst:.1f}s -> {verdict}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wifipicker-cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("aps")
    p = sub.add_parser("probe")
    p.add_argument("--speed", action="store_true")
    sub.add_parser("snapshot")
    g = sub.add_parser("switch-gap")
    g.add_argument("profile")
    g.add_argument("--no-restore", action="store_true",
                   help="stay on the tested profile instead of returning to the original network")
    g.add_argument("--back", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    handlers = {"list": cmd_list, "aps": cmd_aps, "probe": cmd_probe, "snapshot": cmd_snapshot,
                "switch-gap": cmd_switch_gap}
    try:
        from .wlan_native import create_client
        client = create_client()
        print(f"(Wi-Fi backend: {client.backend})", file=sys.stderr)
        return handlers[args.cmd](client, args)
    except WlanError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
