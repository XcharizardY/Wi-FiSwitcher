"""Command-line checks for the build phases and the first-steps tests.

  python -m wifipicker.cli list                 # phase 1: profiles, current, visible
  python -m wifipicker.cli probe [--speed]      # phase 2: one probe of the current network
  python -m wifipicker.cli snapshot             # saved profile order + connection modes
  python -m wifipicker.cli switch-gap NAME [--back]   # risk test: switch gap and side effects
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from dataclasses import asdict

from .probe import probe, tcp_connect_ms
from .scoring import sample_quality
from .wlan import WlanClient, WlanError


def longest_gap(samples: list[tuple[float, bool]]) -> float:
    """Longest time between two successful pings (or from the last success to the end)."""
    worst, last_ok = 0.0, None
    for t, ok in samples:
        if ok:
            if last_ok is not None:
                worst = max(worst, t - last_ok)
            last_ok = t
    if samples and last_ok is not None and not samples[-1][1]:
        worst = max(worst, samples[-1][0] - last_ok)
    return worst


def _snapshot(wlan: WlanClient, iface: str | None) -> list[dict]:
    return [{"name": p.name, "connection_mode": p.connection_mode} for p in wlan.profiles(iface)]


def _measure(wlan: WlanClient, iface: str, target: str) -> tuple[float, bool]:
    samples: list[tuple[float, bool]] = []
    stop = threading.Event()

    def pinger():
        while not stop.is_set():
            ok = tcp_connect_ms("1.1.1.1", 443, 0.5) is not None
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


def cmd_probe(_wlan, args) -> int:
    start = time.perf_counter()
    r = probe(speed_test=args.speed)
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
    gap, ok = _measure(wlan, iface, args.profile)
    print(f"{origin} -> {args.profile}: {'connected' if ok else 'FAILED'}, longest gap {gap:.1f}s")
    gaps = [gap]
    if args.back:
        gap, ok = _measure(wlan, iface, origin)
        print(f"{args.profile} -> {origin}: {'connected' if ok else 'FAILED'}, longest gap {gap:.1f}s")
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
    worst = max(gaps)
    verdict = ("fast: idle-only tests are enough" if worst <= 3 else
               "slow: plan on a second adapter" if worst >= 10 else "in between: test more")
    print(f"\nWorst gap {worst:.1f}s -> {verdict}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wifipicker-cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p = sub.add_parser("probe")
    p.add_argument("--speed", action="store_true")
    sub.add_parser("snapshot")
    g = sub.add_parser("switch-gap")
    g.add_argument("profile")
    g.add_argument("--back", action="store_true", help="switch back afterwards and measure again")
    args = parser.parse_args(argv)
    handlers = {"list": cmd_list, "probe": cmd_probe, "snapshot": cmd_snapshot, "switch-gap": cmd_switch_gap}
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
