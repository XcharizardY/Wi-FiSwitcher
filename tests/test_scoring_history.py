from wifipicker.cli import longest_gap
from wifipicker.history import History
from wifipicker.probe import ProbeResult, summarize
from wifipicker.scoring import network_score, recent_score, sample_quality, signal_factor

NOW = 1_000_000.0


def good(ts):
    return ProbeResult(ts, True, 20, 2, 0.0, 100, False)


def bad(ts):
    return ProbeResult(ts, True, 280, 45, 0.3, 1, False)


def test_quality_ordering():
    assert sample_quality(good(NOW)) > 90
    assert sample_quality(bad(NOW)) < 20
    assert sample_quality(ProbeResult.failed("x", NOW)) == 0
    assert sample_quality(ProbeResult(NOW, False, 20, 1, 0, 50, True)) == 0


def test_ranks_fake_networks():
    a = network_score([good(NOW - 60)], 80, NOW)
    b = network_score([bad(NOW - 60)], 80, NOW)
    c = network_score([good(NOW - 60)], 30, NOW)
    assert a > c > b


def test_old_data_counts_less():
    improving = network_score([bad(NOW - 5 * 86400), good(NOW - 60)], 80, NOW)
    declining = network_score([good(NOW - 5 * 86400), bad(NOW - 60)], 80, NOW)
    assert improving > declining


def test_failed_or_captive_latest_scores_zero():
    assert network_score([good(NOW - 100), ProbeResult.failed("x", NOW)], 90, NOW) == 0
    captive = ProbeResult(NOW, False, 20, 1, 0, None, True)
    assert network_score([good(NOW - 100), captive], 90, NOW) == 0
    assert network_score([], 90, NOW) is None


def test_summarize():
    latency, jitter, loss = summarize([[10, 12, None], [20, 20, 20]])
    assert latency == 20 and abs(loss - 1 / 6) < 1e-9 and abs(jitter - 2 / 3) < 1e-9


def test_history_roundtrip():
    h = History(":memory:")
    h.add("Home", "aa", good(NOW - 10))
    h.add("Home", "aa", bad(NOW))
    h.add("Other", "", ProbeResult.failed("connect failed", NOW))
    rows = h.recent("Home")
    assert [r.latency_ms for r in rows] == [20, 280]
    assert h.last_tested("Home") == NOW and h.last_tested("Nope") is None
    assert h.prune(NOW - 5) == 1


def test_longest_gap():
    samples = [(0.0, True), (0.2, True), (0.4, False), (1.0, False), (2.2, True), (2.4, True)]
    assert abs(longest_gap(samples) - 2.0) < 1e-9


def test_recent_score_matches_signal_scale():
    assert signal_factor(None) == 0.85
    assert signal_factor(100) == 1.0
    assert abs(signal_factor(50) - 0.85) < 1e-9
    assert recent_score(80, 100) == 80.0
    assert recent_score(80, 50) == 68.0


def test_history_last_returns_latest_result():
    h = History(":memory:")
    assert h.last("Home") is None
    h.add("Home", "aa", good(NOW - 10))
    h.add("Home", "aa", ProbeResult.failed("x", NOW))
    last = h.last("Home")
    assert last is not None and not last.ok and last.ts == NOW and last.latency_ms is None
