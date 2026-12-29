"""Fit local = pivot + offset + rate * (reference - pivot) from paired observations."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import pairwise
from math import fsum, sqrt
from statistics import median

from .sampling import gap_limit
from .series import Series
from .signal import signal_pairs
from .timebase import SECOND, seconds

Pair = tuple[int, int]
_SLOPE_SAMPLE = 65


@dataclass(frozen=True)
class Clock:
    pivot: int
    offset: Fraction
    rate: Fraction

    def residual(self, pair: Pair) -> Fraction:
        x, y = pair
        return y - self.pivot - self.offset - (x - self.pivot) * self.rate

    def correct(self, local: int) -> int:
        return round(self.pivot + (local - self.pivot - self.offset) / self.rate)


def _rate(sample: list[Pair]) -> Fraction:
    # Give each anchor one vote. A bad endpoint in four pairs contaminates
    # half the individual slopes but only one of the per-anchor medians.
    return median(median(Fraction(b - a, y - x) for y, b in sample if x != y) for x, a in sample)


def _twice_median(values: list[int]) -> int:
    """Represent half ticks exactly, including for epochs beyond float precision."""
    values.sort()
    return values[(len(values) - 1) // 2] + values[len(values) // 2]


def _rates(pairs: list[Pair]) -> Iterator[tuple[str, Fraction]]:
    n = len(pairs)
    if n <= _SLOPE_SAMPLE:
        yield "all", _rate(pairs)
        return

    indices = [i * (n - 1) // (_SLOPE_SAMPLE - 1) for i in range(_SLOPE_SAMPLE)]
    yield "evenly_spaced", _rate([pairs[i] for i in indices])

    # Periodic errors can align exactly with the sampled indices. Use all
    # events for a second estimate. Doubling both coordinates preserves slope.
    count = min(_SLOPE_SAMPLE, n // 3)
    anchors = []
    for i in range(count):
        block = pairs[i * n // count : (i + 1) * n // count]
        x = _twice_median([ref for ref, _ in block])
        delay = _twice_median([local - ref for ref, local in block])
        anchors.append((x, x + delay))
    yield "blocks", _rate(anchors)


def _candidate(pairs: list[Pair], rate: Fraction) -> tuple[Clock, Fraction]:
    pivot = pairs[0][0]
    offset = median(y - pivot - rate * (x - pivot) for x, y in pairs)
    model = Clock(pivot, offset, rate)
    return model, median(abs(model.residual(pair)) for pair in pairs)


def _screen(pairs: list[Pair]) -> tuple[list[Pair], list[Pair], dict]:
    """Rank on all original pairs, breaking ties in favor of the first rate."""
    candidates = {name: _candidate(pairs, rate) for name, rate in _rates(pairs)}
    winner = min(candidates, key=lambda name: candidates[name][1])
    model, error = candidates[winner]
    # Two ticks cover timestamp rounding when the majority fit exactly.
    cutoff = max(2, 6 * error)
    kept, rejected = [], []
    for pair in pairs:
        (kept if abs(model.residual(pair)) <= cutoff else rejected).append(pair)
    return (
        kept,
        rejected,
        {
            "strategy": winner,
            "median_error_ns": {name: float(err) for name, (_, err) in candidates.items()},
            "cutoff_ns": float(cutoff),
        },
    )


def _fit(pairs: list[Pair]) -> Clock:
    pivot = pairs[0][0]
    if len(pairs) == 1:
        return Clock(pivot, Fraction(pairs[0][1] - pivot), Fraction(1))
    # Exact centered least squares. No conversion of epoch timestamps to floats.
    n = len(pairs)
    sx = sy = sxx = sxy = 0
    for ref, local in pairs:
        x, y = ref - pivot, local - pivot
        sx += x
        sy += y
        sxx += x * x
        sxy += x * y
    rate = Fraction(n * sxy - sx * sy, n * sxx - sx * sx)
    return Clock(pivot, (sy - rate * sx) / n, rate)


def _support(kept: list[Pair], sensor: Series) -> dict:
    """Measure both tails on the unmodified local clock, independent of grid bounds."""
    first_ref, first = kept[0]
    last_ref, last = kept[-1]
    before, after = first - sensor.times[0], sensor.times[-1] - last
    span = last - first
    return {
        "reference_start": seconds(first_ref),
        "reference_end": seconds(last_ref),
        "local_start": seconds(first),
        "local_end": seconds(last),
        "local_span": seconds(span),
        "before": seconds(before),
        "after": seconds(after),
        "long_extrapolation": len(kept) > 1 and max(before, after) > span,
    }


def calibrate(
    reference: Series,
    sensor: Series,
    *,
    mode: str,
    max_lag: int | None,
    reference_limit: int | None,
    sensor_gap: str,
) -> tuple[Series, dict]:
    info = {"applied": False, "drift_ppm": None, "offset_seconds": None}
    if reference is sensor:
        return sensor, {**info, "status": "reference"}
    if mode == "off":
        return sensor, {**info, "status": "disabled"}

    matches = sorted(
        (reference.markers[key], index)
        for key, index in sensor.markers.items()
        if key in reference.markers
    )
    info.update(
        source="sync", pairs=len(matches), unmatched_sync=len(sensor.markers) - len(matches)
    )
    # A positive-rate clock must preserve the order of *every* shared ID.
    # A regression could otherwise hide an inversion by discarding one event.
    for a, b in pairwise(matches):
        if sensor.times[a[1]] >= sensor.times[b[1]]:
            info["conflict"] = [
                {
                    "reference": seconds(reference.times[i]),
                    "local": seconds(sensor.times[j]),
                    "reference_line": reference.lines[i],
                    "local_line": sensor.lines[j],
                }
                for i, j in (a, b)
            ]
            return sensor, {**info, "status": "inconsistent_pairs"}

    pairs = [(reference.times[i], sensor.times[j]) for i, j in matches]
    if not pairs and max_lag is not None:
        pairs, info["signal"] = signal_pairs(
            reference,
            sensor,
            reference_limit,
            gap_limit(sensor.times, sensor_gap),
            max_lag,
        )
        info.update(source="signal", pairs=len(pairs))
    if not pairs or (info["source"] == "signal" and len(pairs) < 3):
        return sensor, {**info, "status": "insufficient_evidence"}

    kept, rejected = pairs, []
    if len(pairs) >= 4:
        kept, rejected, info["screening"] = _screen(pairs)
    info["inliers"] = len(kept)
    info["rejected"] = [{"reference": seconds(x), "local": seconds(y)} for x, y in rejected]
    if len(kept) < min(3, len(pairs)) or any(b[1] <= a[1] for a, b in pairwise(kept)):
        return sensor, {**info, "status": "inconsistent_pairs"}
    model = _fit(kept)
    errors = [float(model.residual(pair) / SECOND) for pair in kept]
    info.update(
        status="estimated" if len(kept) > 1 else "offset_only",
        pivot=seconds(model.pivot),
        support=_support(kept, sensor),
        residual_dof=max(0, len(kept) - 2),
        offset_seconds=float(model.offset / SECOND),
        drift_ppm=float((model.rate - 1) * 1_000_000) if len(kept) > 1 else None,
        rmse_seconds=sqrt(fsum(e * e for e in errors) / len(errors)),
        max_error_seconds=max(map(abs, errors)),
    )
    if mode == "report":
        return sensor, info
    times = [model.correct(t) for t in sensor.times]
    if any(b <= a for a, b in pairwise(times)):
        raise ValueError("clock correction merges distinct timestamps at nanosecond precision")
    info["applied"] = True
    return replace(sensor, times=times), info
