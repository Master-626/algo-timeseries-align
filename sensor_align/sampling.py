"""Gap-aware interpolation and diagnostics in the chosen clock domain."""

import math
import sys
from bisect import bisect_left
from collections.abc import Iterator
from fractions import Fraction
from itertools import pairwise
from statistics import median

from .series import Series
from .timebase import duration, seconds

METHODS = ("linear", "nearest", "previous", "next", "exact")
STATUSES = (*METHODS, "outside", "gap", "unmatched")
_TINY = 2 * sys.float_info.min


def gap_limit(times: list[int], rule: str) -> int | None:
    if rule == "none":
        return None
    if rule != "auto":
        return duration(rule)
    if len(times) < 2:
        return None
    deltas = sorted(b - a for a, b in pairwise(times))
    # Floor the cutoff to whole ticks. All observed durations are integral.
    middle = len(deltas) // 2
    return 3 * (deltas[middle] + deltas[(len(deltas) - 1) // 2]) // 2


def _sample(
    series: Series, t: int, right: int, method: str, limit: int | None
) -> tuple[float | None, str]:
    times, values = series.times, series.values
    if right < len(times) and times[right] == t:
        return values[right], "exact"
    if right == 0 or right == len(times):
        return None, "outside"
    left = right - 1
    width = times[right] - times[left]
    if limit is not None and width > limit:
        return None, "gap"
    if method == "exact":
        return None, "unmatched"
    distance = t - times[left]
    if method == "nearest":
        return values[left if 2 * distance <= width else right], method
    if method == "previous":
        return values[left], method
    if method == "next":
        return values[right], method

    a, b = values[left], values[right]
    # Start from the closer endpoint. Avoid b - a overflow for opposite signs.
    if 2 * distance > width:
        a, b, distance = b, a, width - distance
    weight = distance / width
    if a == b:
        return a, method
    if (a < 0) != (b < 0):
        p, q = a * (1 - weight), b * weight
        if abs(p + q) > 8 * math.ulp(max(abs(p), abs(q))):
            return p + q, method
    elif max(abs(a), abs(b)) >= _TINY:
        return a + weight * (b - a), method
    # Severe cancellation or tiny values. Weight the actual binary inputs
    # by integer distances and round only the final result.
    numerator = (width - distance) * Fraction(a) + distance * Fraction(b)
    return float(numerator / width), method


def linear_at(series: Series, t: int, limit: int | None) -> float | None:
    return _sample(series, t, bisect_left(series.times, t), "linear", limit)[0]


def resample(
    series: Series, grid: range, method: str, limit: int | None
) -> Iterator[tuple[float | None, str]]:
    right = 0
    for tick in grid:
        while right < len(series.times) and series.times[right] < tick:
            right += 1
        yield _sample(series, tick, right, method, limit)


def diagnostics(
    series: Series,
    limit: int | None,
    window: int,
    threshold: float,
    *,
    outlier_check: dict | None = None,
) -> tuple[list[dict], list[dict]]:
    """Split at gaps, then test only complete, centered windows of observations."""
    times, values = series.times, series.values
    gaps, outliers = [], []
    radius = window // 2
    segment = 0
    tested = 0
    for end in range(len(times)):
        if end and limit is not None and times[end] - times[end - 1] > limit:
            gaps.append(
                {
                    "start": seconds(times[end - 1]),
                    "end": seconds(times[end]),
                    "duration": seconds(times[end] - times[end - 1]),
                }
            )
            segment = end
        if not window or end - segment + 1 < window:
            continue
        tested += 1
        center = end - radius
        block = values[end + 1 - window : end + 1]
        baseline = median(block)
        spread = median(abs(x - baseline) for x in block)
        deviation = values[center] - baseline
        if deviation == 0:
            continue
        # A state transition can also give a zero MAD. With no scale estimate,
        # require a single excursion in an otherwise constant window.
        if not spread and block.count(baseline) != window - 1:
            continue
        score = None
        if spread:
            if abs(deviation) < _TINY:
                # Normalize before scaling to avoid losing a subnormal numerator.
                score = 0.6745 * (deviation / spread)
            elif math.isfinite(deviation):
                score = 0.6745 * deviation / spread
            else:
                # Opposite finite extremes can overflow the subtraction even
                # when the normalized deviation is small.
                score = 0.6745 * (values[center] / spread - baseline / spread)
        if score is not None and abs(score) <= threshold:
            continue
        outliers.append(
            {
                "line": series.lines[center],
                "timestamp": seconds(times[center]),
                "value": values[center],
                "median": baseline,
                "mad": spread,
                "score": score if score is not None and math.isfinite(score) else None,
            }
        )
    if outlier_check is not None:
        outlier_check.update(enabled=window != 0, tested_centers=tested)
    return gaps, outliers
