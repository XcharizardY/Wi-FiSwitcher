"""Network quality probes: TCP-connect latency, jitter, loss, small speed test, captive portal check."""
from __future__ import annotations

import socket
import statistics
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

DEFAULT_ENDPOINTS = (("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443))
CAPTIVE_URL = "http://www.msftconnecttest.com/connecttest.txt"
CAPTIVE_EXPECTED = "Microsoft Connect Test"
DOWNLOAD_URL = "https://speed.cloudflare.com/__down?bytes={n}"
USER_AGENT = "WifiPicker/0.1"


@dataclass
class ProbeResult:
    ts: float
    ok: bool
    latency_ms: float | None
    jitter_ms: float | None
    loss: float
    speed_mbps: float | None
    captive: bool
    error: str = ""

    @classmethod
    def failed(cls, error: str, ts: float | None = None) -> "ProbeResult":
        return cls(ts or time.time(), False, None, None, 1.0, None, False, error)


def tcp_connect_ms(host: str, port: int, timeout: float) -> float | None:
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError:
        return None
    return (time.perf_counter() - start) * 1000


def _endpoint_samples(host: str, port: int, count: int, timeout: float) -> list[float | None]:
    samples = []
    for i in range(count):
        samples.append(tcp_connect_ms(host, port, timeout))
        if i < count - 1:
            time.sleep(0.05)
    return samples


def summarize(per_endpoint: list[list[float | None]]) -> tuple[float | None, float | None, float]:
    """Return (median latency, mean jitter, loss fraction)."""
    total = sum(len(s) for s in per_endpoint)
    good = [v for s in per_endpoint for v in s if v is not None]
    loss = 1.0 if total == 0 else 1 - len(good) / total
    if not good:
        return None, None, loss
    diffs = []
    for s in per_endpoint:
        vals = [v for v in s if v is not None]
        diffs += [abs(b - a) for a, b in zip(vals, vals[1:])]
    jitter = statistics.fmean(diffs) if diffs else 0.0
    return statistics.median(good), jitter, loss


def check_captive(timeout: float = 1.5) -> bool | None:
    """True when a portal intercepts the request, None when it could not be checked."""
    req = urllib.request.Request(CAPTIVE_URL, headers={"Cache-Control": "no-cache", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(256).decode("ascii", "replace").strip()
            final_url = resp.geturl()
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return body != CAPTIVE_EXPECTED or final_url != CAPTIVE_URL


def download_mbps(n_bytes: int, time_limit: float) -> float | None:
    req = urllib.request.Request(DOWNLOAD_URL.format(n=int(n_bytes)), headers={"User-Agent": USER_AGENT})
    start = time.perf_counter()
    got = 0
    try:
        with urllib.request.urlopen(req, timeout=time_limit) as resp:
            while got < n_bytes and time.perf_counter() - start < time_limit:
                chunk = resp.read(65536)
                if not chunk:
                    break
                got += len(chunk)
    except (urllib.error.URLError, OSError, ValueError):
        pass
    elapsed = time.perf_counter() - start
    if got < 16384 or elapsed <= 0:
        return None
    return got * 8 / elapsed / 1e6


def probe(endpoints=DEFAULT_ENDPOINTS, samples: int = 3, timeout: float = 0.8,
          speed_test: bool = False, download_bytes: int = 500_000, download_limit: float = 2.0) -> ProbeResult:
    """Probe the current network. Finishes in under 5 seconds."""
    ts = time.time()
    with ThreadPoolExecutor(max_workers=len(endpoints) + 1) as pool:
        captive_future = pool.submit(check_captive)
        futures = [pool.submit(_endpoint_samples, h, p, samples, timeout) for h, p in endpoints]
        per_endpoint = [f.result() for f in futures]
        captive = captive_future.result() is True
    latency, jitter, loss = summarize(per_endpoint)
    ok = loss < 1.0 and not captive
    speed = download_mbps(download_bytes, download_limit) if ok and speed_test else None
    error = "captive portal" if captive else ("no endpoint reachable" if loss >= 1.0 else "")
    return ProbeResult(ts, ok, latency, jitter, loss, speed, captive, error)
