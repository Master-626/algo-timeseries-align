import math

import pytest

from sensor_align.sampling import METHODS, diagnostics, gap_limit, resample
from sensor_align.series import Series
from sensor_align.timebase import duration, seconds, timestamp


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1700000000.000000001", "1700000000.000000001"),
        ("1969-12-31T23:59:59.999999999Z", "-0.000000001"),
        ("1970-01-01 08:00:00+08:00", "0"),
        ("1970-01-01T00:00:00.125-01:00", "3600.125"),
        ("-.500", "-0.5"),
        ("1e-9", "0.000000001"),
        ("-0", "0"),
    ],
)
def test_time_round_trip(text, expected):
    ticks = timestamp(text)
    assert seconds(ticks) == expected
    assert timestamp(expected) == ticks


@pytest.mark.parametrize(
    "text",
    [
        "",
        "NaN",
        "-Infinity",
        "1e-10",
        "0x10",
        "1e999999",
        "1e-999999",
        "2020-01-01T00:00:00",
        "2024-02-30T12:00:00Z",
        "1970-01-01T00:00:00+01:68",
    ],
)
def test_bad_timestamps(text):
    with pytest.raises(ValueError):
        timestamp(text)


def test_input_units_and_duration():
    assert timestamp("1.234567", "ms") == 1234567
    assert timestamp("1.2", "us") == 1200
    assert timestamp("1000", "ns") == 1000
    assert duration("1.1e-3") == 1100000
    with pytest.raises(ValueError):
        timestamp("1.2", "ns")


def example(times, values):
    return Series(times, values, list(range(2, len(times) + 2)), {})


@pytest.mark.parametrize(
    ("method", "interior"),
    [
        ("linear", [3.0, 5.0, 7.0]),
        ("nearest", [1, 1, 9]),
        ("previous", [1, 1, 1]),
        ("next", [9, 9, 9]),
        ("exact", [None, None, None]),
    ],
)
def test_methods_equal_cutoff_and_tie_breaking(method, interior):
    data = example([1, 5], [1, 9])
    cells = list(resample(data, range(7), method, 4))
    assert [v for v, _ in cells] == [None, 1, *interior, 9, None]
    fill = "unmatched" if method == "exact" else method
    assert [s for _, s in cells] == ["outside", "exact", fill, fill, fill, "exact", "outside"]


@pytest.mark.parametrize("method", METHODS)
def test_gap_interior_always_blank(method):
    data = example([0, 2, 7, 8], [0, 1, 5, 6])
    cells = list(resample(data, range(2, 8), method, 4))
    assert cells == [(1, "exact")] + [(None, "gap")] * 4 + [(5, "exact")]


def test_gap_threshold_and_single_sample():
    assert gap_limit([0, 2, 5, 9, 60], "auto") == 10
    assert gap_limit([0, 2, 5, 60], "auto") == 9
    assert gap_limit([0, 1, 9], "none") is None
    assert gap_limit([7], "auto") is None
    cells = resample(example([7], [3]), range(6, 9), "previous", None)
    assert list(cells) == [(None, "outside"), (3, "exact"), (None, "outside")]


def test_irregular_scan_matches_independent_linear_function():
    ticks = [-13, -7, -6, 0, 11, 15, 17, 25]
    data = example(ticks, [3 * t - 1 for t in ticks])
    grid = range(-13, 26)
    cells = list(resample(data, grid, "linear", None))
    assert [v for v, _ in cells] == pytest.approx([3 * t - 1 for t in grid])
    assert [t for t, (_, s) in zip(grid, cells) if s == "exact"] == ticks


def test_large_opposite_signs_stay_finite():
    data = example([0, 4], [-1.7e308, 1.7e308])
    cells = list(resample(data, range(5), "linear", None))
    assert all(math.isfinite(v) for v, _ in cells)
    assert cells[2] == (0.0, "linear")


def test_large_opposite_signs_do_not_create_false_outliers():
    data = example(list(range(5)), [-1e307, 9e307, -1.7e308, 1.7e308, 1.6e308])
    assert diagnostics(data, None, 5, 3.5)[1] == []
    score = diagnostics(data, None, 5, 2)[1][0]["score"]
    assert score == pytest.approx(-0.6745 * 2.6 / 0.8)


def test_spikes_and_steps_with_zero_mad():
    ticks = list(range(5))
    data = example(ticks, [2, 2, -91, 2, 2])
    _, spikes = diagnostics(data, None, 5, 3.5)
    assert len(spikes) == 1
    assert spikes[0]["line"] == 4
    assert spikes[0]["mad"] == 0 and spikes[0]["score"] is None
    assert diagnostics(example(ticks, [1, 1, 0, 1, 0]), None, 5, 3.5)[1] == []
    assert diagnostics(data, None, 0, 3.5)[1] == []


def test_windows_break_at_gaps_and_threshold_is_strict():
    data = example([0, 1, 2, 50, 51], [1, 2, 13, 3, 4])
    assert diagnostics(data, 5, 5, 3.5)[1] == []
    spikes = diagnostics(data, None, 5, 3.5)[1]
    assert spikes[0]["score"] == pytest.approx(6.745)
    assert diagnostics(data, None, 5, spikes[0]["score"])[1] == []


@pytest.mark.parametrize(
    ("values", "tick", "expected"),
    [
        ([-1e16, 2e16], 1, 0),
        ([2e16, -1e16], 2, 0),
        ([-1e16, 2e16 + 4], 1, 4 / 3),
        ([math.ulp(0.0), 0], 1, math.ulp(0.0)),
    ],
)
def test_linear_near_zero_rounds_once(values, tick, expected):
    data = example([0, 3], values)
    assert list(resample(data, range(tick, tick + 1), "linear", None)) == [(expected, "linear")]


def test_same_sign_subnormal_midpoint_rounds_to_even():
    data = example([0, 2], [math.ulp(0.0), 0])
    assert list(resample(data, range(1, 2), "linear", None)) == [(0, "linear")]


@pytest.mark.parametrize("scale", [1.0, math.ulp(0.0), -math.ulp(0.0)])
def test_subnormal_modified_score_preserves_decision(scale):
    data = example(list(range(5)), [x * scale for x in (-2, -2, 11, 0, 2)])
    _, spikes = diagnostics(data, None, 5, 3.5)
    assert len(spikes) == 1 and spikes[0]["line"] == 4
    assert spikes[0]["score"] == pytest.approx(math.copysign(3.70975, scale))
    assert diagnostics(data, None, 5, abs(spikes[0]["score"]))[1] == []
