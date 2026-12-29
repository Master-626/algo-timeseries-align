from math import cos, sin

import pytest

from sensor_align.clocks import calibrate
from sensor_align.sampling import gap_limit
from sensor_align.series import Series
from sensor_align.signal import _peak, _refine
from sensor_align.timebase import SECOND, seconds


def channel(times, data=None, marks=None):
    return Series(times, data or [1.0] * len(times), list(range(len(times))), marks or {})


def compare(ref, sensor, mode="correct", lag=None):
    return calibrate(
        ref,
        sensor,
        mode=mode,
        max_lag=lag,
        reference_limit=gap_limit(ref.times, "auto"),
        sensor_gap="auto",
    )


def test_large_epoch_mixed_cadence_one_bad_anchor():
    origin = 1_700_000_000_000_000_001
    offsets = [0, 500000, 1500000, 2800000, 4400000, 9900000]
    ticks = [origin + t for t in offsets]
    ids = {str(i): i for i in range(6)}
    ref = channel(ticks, marks=ids)
    wanted = [*ticks[:3], origin + 2_000_000, *ticks[3:]]
    raw = [t - 9 + (t - origin) // 10000 for t in wanted]
    # The fourth sync event is on the wrong observation.
    sensor = channel(raw, marks={"0": 0, "1": 1, "2": 2, "3": 3, "4": 5, "5": 6})
    result, info = compare(ref, sensor)
    assert result.times == wanted
    assert sensor.times == raw
    assert info["pivot"] == seconds(origin)
    assert info["drift_ppm"] == 100
    assert info["offset_seconds"] == -9e-9
    assert info["rmse_seconds"] == 0
    assert info["rejected"] == [{"reference": seconds(ticks[3]), "local": seconds(raw[3])}]


def test_clock_modes_and_matched_markers_take_precedence():
    ids = {"start": 0, "finish": 1}
    ref = channel([10, 1010], marks=ids)
    sensor = channel([15, 1014], marks=ids)
    result, info = compare(ref, sensor, "report", lag=1)
    assert result is sensor and not info["applied"]
    assert info["source"] == "sync"
    assert info["drift_ppm"] == -1000
    assert compare(ref, sensor)[0].times == ref.times
    assert compare(ref, sensor, "off")[1]["status"] == "disabled"
    assert compare(ref, ref)[1]["status"] == "reference"


@pytest.mark.parametrize("bad", [0, 1, 2, 3])
def test_one_wrong_marker_among_four_even_at_an_endpoint(bad):
    marks = {str(i): i for i in range(4)}
    times = [0, 1000, 2000, 3000]
    raw = [t + 50 + 500 * (i == bad) for i, t in enumerate(times)]
    _, info = compare(channel(times, marks=marks), channel(raw, marks=marks))
    assert info["inliers"] == 3
    assert info["rejected"][0]["local"] == seconds(raw[bad])
    assert info["offset_seconds"] == 50e-9
    assert info["drift_ppm"] == 0


def test_missing_or_single_marker_never_implies_zero_drift():
    ref = channel([100, 200], marks={"pulse": 0})
    sensor = channel([10, 20], marks={"pulse": 0, "unpaired": 1})
    result, info = compare(ref, sensor)
    assert result.times == [100, 110]
    assert info["drift_ppm"] is None and info["status"] == "offset_only"
    assert info["unmatched_sync"] == 1
    plain = channel([10, 20])
    result, info = compare(ref, plain)
    assert result is plain and info["drift_ppm"] is None
    assert not info["applied"] and info["status"] == "insufficient_evidence"


def test_inconsistent_marker_order():
    ref = channel([0, 2, 4], marks={"a": 0, "b": 1, "c": 2})
    sensor = channel([2, 4, 6], marks={"a": 0, "b": 2, "c": 1})
    result, info = compare(ref, sensor)
    assert result is sensor
    assert info["status"] == "inconsistent_pairs"


def test_collapsed_corrected_times_are_an_error():
    ref = channel([0, 1], marks={"a": 0, "b": 1})
    sensor = channel([0, 1, 3], marks={"a": 0, "b": 2})
    with pytest.raises(ValueError, match="merges distinct"):
        compare(ref, sensor)


def test_independently_sampled_waveform_with_rate_offset_and_gain():
    def wave(t):
        x = t / SECOND
        return sin(4 * x) + 0.4 * cos(8 * x + 0.04 * x * x) + 0.2 * sin(2.3 * x)

    a = [i * 100_000_000 + i % 4 * 2_000_000 for i in range(151)]
    b = [i * 80_000_000 + i % 3 * 1_000_000 for i in range(188)]
    ref = channel(a, [wave(t) for t in a])
    local = [t - 200_000_000 - t // 1000 for t in b]
    sensor = channel(local, [7 + 3 * wave(t) for t in b])
    result, info = compare(ref, sensor, lag=400_000_000)
    assert info["source"] == "signal" and info["inliers"] >= 6
    assert info["drift_ppm"] == pytest.approx(-1000, abs=30)
    assert max(abs(x - y) for x, y in zip(result.times, b)) < 1_000_000


@pytest.mark.parametrize("periodic", [True, False])
def test_flat_or_repeating_signal_cannot_select_a_unique_lag(periodic):
    times = [i * 100_000_000 for i in range(120)]
    data = [i % 4 if periodic else 1.0 for i in range(120)]
    sensor = channel(times, data)
    result, info = compare(channel(times, data), sensor, lag=800_000_000)
    assert result is sensor and not info["applied"]
    assert info["status"] == "insufficient_evidence"


@pytest.mark.parametrize(
    ("scores", "reason"),
    [
        ([0.6, 0.7, 0.3, 0.1, 0], "weak"),
        ([0.1, 0.2, 0.4, 0.8, 0.99], "boundary"),
        ([0.3, 0.99, 0.3, 0.98, 0.3], "ambiguous"),
        ([0.1, 0.95, None, 0.7, 0.1], "missing_or_flat"),
    ],
)
def test_unreliable_correlation_peaks(scores, reason):
    assert _peak([-2, -1, 0, 1, 2], scores) == (None, reason)


@pytest.mark.parametrize("mode", ["report", "correct"])
def test_reversed_pair_cannot_be_screened_out(mode):
    ref = channel([t * SECOND for t in range(5)], marks={k: i for i, k in enumerate("abcde")})
    sensor = channel(
        [t * SECOND for t in (1, 2, 3, 5, 6)], marks={k: i for i, k in enumerate("abced")}
    )
    result, fit = compare(ref, sensor, mode, lag=2)
    assert result is sensor and not fit["applied"]
    assert fit["status"] == "inconsistent_pairs"
    assert fit["offset_seconds"] is fit["drift_ppm"] is None
    assert fit["pairs"] == 5 and fit["source"] == "sync"
    assert "signal" not in fit and "screening" not in fit
    assert [(p["reference_line"], p["local_line"]) for p in fit["conflict"]] == [(3, 4), (4, 3)]


@pytest.mark.parametrize("size", [65, 66, 257])
def test_slope_cap_irregular_epoch_with_drift(size):
    epoch = 1_700_000_000_000_000_001
    ticks = [i * SECOND + (i % 7) * 100_000 for i in range(size)]
    marks = {str(i): i for i in range(size)}
    ref = channel([epoch + x for x in ticks], marks=marks)
    delays = [i * 1_000_000 if i % 4 == 0 else 0 for i in range(size)]
    raw = [epoch + x + x // 5000 + 500_000 + d for x, d in zip(ticks, delays)]
    sensor = channel(raw, marks=marks)
    result, fit = compare(ref, sensor)
    assert fit["drift_ppm"] == 200 and fit["offset_seconds"] == 0.0005
    assert fit["inliers"] == size - (size - 1) // 4
    assert result.times == [epoch + x + round(d * 5000 / 5001) for x, d in zip(ticks, delays)]
    assert sensor.times == raw
    screening = fit["screening"]
    assert len(screening["median_error_ns"]) == (1 if size == 65 else 2)
    errors = screening["median_error_ns"]
    assert errors[screening["strategy"]] == min(errors.values())
    assert screening["cutoff_ns"] == pytest.approx(max(2, 6 * min(errors.values())))
    assert fit["rmse_seconds"] == 0


def test_block_anchors_preserve_half_ticks_on_affine_clock():
    epoch = 1_700_000_000_000_000_001
    # Four samples per block, with an odd number of ticks between the middle two.
    ticks = [(2 * i + (i % 2)) * 5001 for i in range(260)]
    marks = {str(i): i for i in range(len(ticks))}
    ref = channel([epoch + x for x in ticks], marks=marks)
    local = channel([epoch + x - x // 5001 for x in ticks], marks=marks)
    result, fit = compare(ref, local)
    assert result.times == ref.times
    assert fit["screening"] == {
        "strategy": "evenly_spaced",
        "median_error_ns": {"evenly_spaced": 0, "blocks": 0},
        "cutoff_ns": 2,
    }


def test_support_uses_retained_markers_and_raw_tails():
    marks = {str(i): i for i in range(4)}
    ref = channel([0, 10, 20, 30], marks=marks)
    local = channel([-50, -5, 10, 20, 30, 50], marks={str(i): i + 1 for i in range(4)})
    _, fit = compare(ref, local)
    assert fit["inliers"] == 3 and fit["residual_dof"] == 1
    support = fit["support"]
    assert support["reference_start"] == support["local_start"] == seconds(10)
    assert support["before"] == seconds(60) and support["after"] == seconds(20)
    assert support["long_extrapolation"]


@pytest.mark.parametrize(
    ("measured", "expected"),
    [(1.0, (2, "accepted")), (0.7, (0, "accepted")), (None, (None, "missing_or_flat"))],
)
def test_uneven_lag_bracket_uses_actual_vertex_score(measured, expected):
    seen = set()

    def score(t):
        assert t not in seen
        seen.add(t)
        return measured if t == 2 else 1 - ((t - 2) / 50) ** 2

    # After quartering, the closest samples to the vertex bracket it at -4, 0, 10.
    lags, scores = _refine([-15, 0, 40], score)
    assert {-4, 0, 2, 10} <= seen
    assert _peak(lags, scores) == expected


def test_refinement_does_not_bridge_missing_scores():
    def score(t):
        assert t <= 0 or t == 20 or t >= 40
        return {0: 1, 20: None, 40: 0.1}.get(t, 0.2)

    lags, scores = _refine([-20, 0, 20, 40], score)
    assert _peak(lags, scores) == (None, "missing_or_flat")


def test_search_edge_and_plateau_cannot_win():
    lags = [-30, 0, 30]
    assert _peak(*_refine(lags, lambda t: 1 - ((t + 30) / 50) ** 2)) == (None, "boundary")
    assert _peak(*_refine(lags, lambda t: 1 if t <= 0 else 0.9)) == (None, "ambiguous")


@pytest.mark.parametrize("count", [8, 9])
def test_competitors_are_rescored_or_search_abstains_at_cap(count):
    lags = list(range(-960, 961, 40))
    centers = [-878 + i * 200 for i in range(count)]
    seen = set()

    def score(t):
        assert t not in seen
        seen.add(t)
        return 1 - (min(abs(t - c) for c in centers) / 100) ** 2

    assert _peak(*_refine(lags, score)) == (None, "ambiguous")
    assert len(seen) == (105 if count == 8 else 49)
    if count == 8:
        assert set(centers) <= seen
