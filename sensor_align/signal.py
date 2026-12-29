"""Optional, bounded lag search for sensors observing the same waveform."""

from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Iterator
from math import fsum, hypot
from typing import NamedTuple

from .sampling import linear_at
from .series import Series
from .timebase import seconds

_POINTS = 32
_MIN_SAMPLES = 6
_MAX_PEAKS = 8
Score = float | None


def _shape(series: Series, times: list[int], lag: int, limit: int | None) -> list[float] | None:
    values = []
    for t in times:
        value = linear_at(series, t + lag, limit)
        if value is None:
            return None
        values.append(value)
    # Scale first so even very large finite measurements can be centered.
    scale = max(map(abs, values))
    if not scale:
        return None
    scaled = [v / scale for v in values]
    mean = fsum(scaled) / len(scaled)
    centered = [v - mean for v in scaled]
    norm = hypot(*centered)
    if norm < 1e-12:
        return None
    return [v / norm for v in centered]


class _Peak(NamedTuple):
    first: int
    last: int
    score: float


def _maxima(scores: list[Score]) -> list[_Peak]:
    """Collect local maxima within valid runs, merging equal adjacent scores."""
    peaks = []
    i = 0
    while i < len(scores):
        score = scores[i]
        if score is None:
            i += 1
            continue
        j = i
        while j + 1 < len(scores) and scores[j + 1] == score:
            j += 1
        left = scores[i - 1] if i else None
        right = scores[j + 1] if j + 1 < len(scores) else None
        if (left is None or score > left) and (right is None or score > right):
            peaks.append(_Peak(i, j, score))
        i = j + 1
    return sorted(peaks, key=lambda p: p.score, reverse=True)


def _ambiguous(peaks: list[_Peak]) -> bool:
    return len(peaks) > _MAX_PEAKS or any(
        p.first != p.last and p.score == peaks[0].score for p in peaks
    )


def _quarters(lags: list[int], scores: list[Score], peak: _Peak) -> Iterator[int]:
    for i in (peak.first - 1, peak.last):
        if i < 0 or i + 1 == len(lags) or scores[i] is None or scores[i + 1] is None:
            continue
        width = lags[i + 1] - lags[i]
        for k in (1, 2, 3):
            yield lags[i] + (k * width + 2) // 4


def _vertex(lags: list[int], scores: list[Score], peak: _Peak) -> Iterator[int]:
    """Propose one interior point using a quadratic in actual lag coordinates."""
    i = peak.first
    if i != peak.last or i == 0 or i + 1 == len(lags):
        return
    left, right = scores[i - 1], scores[i + 1]
    if left is None or right is None:
        return
    h_left, h_right = lags[i] - lags[i - 1], lags[i + 1] - lags[i]
    m_left = (peak.score - left) / h_left
    m_right = (right - peak.score) / h_right
    a = (m_right - m_left) / (h_left + h_right)
    if a < 0:
        b = m_left + a * h_left
        delta = round(-b / (2 * a))
        if -h_left < delta < h_right:
            yield lags[i] + delta


def _refine(lags: list[int], score: Callable[[int], Score]) -> tuple[list[int], list[Score]]:
    """Rescore each distinct proposal once. Never rank a predicted score."""
    measured = {lag: score(lag) for lag in lags}
    for propose in (_quarters, _vertex):
        scores = [measured[lag] for lag in lags]
        peaks = _maxima(scores)
        if not peaks or _ambiguous(peaks):
            break
        for peak in peaks:
            for lag in propose(lags, scores, peak):
                if lag not in measured:
                    measured[lag] = score(lag)
        lags = sorted(measured)
    return lags, [measured[lag] for lag in lags]


def _peak(
    lags: list[int], scores: list[Score], detail: dict | None = None
) -> tuple[int | None, str]:
    peaks = _maxima(scores)
    if detail is not None:
        detail["evaluations"] = len(lags)
        detail["peak_count"] = len(peaks)
        detail["top_peaks"] = [{"lag": seconds(lags[p.first]), "score": p.score} for p in peaks[:2]]
    if not peaks:
        return None, "missing_or_flat"
    i, _, best = peaks[0]
    if _ambiguous(peaks):
        return None, "ambiguous"
    if best < 0.8:
        return None, "weak"
    if len(peaks) > 1 and peaks[1].score >= best - 0.02:
        return None, "ambiguous"
    if i == 0 or i == len(lags) - 1:
        return None, "boundary"
    left, right = scores[i - 1], scores[i + 1]
    if left is None or right is None:
        return None, "missing_or_flat"
    if 2 * best - left - right < 1e-10:
        return None, "ambiguous"
    return lags[i], "accepted"


def _enough_samples(series: Series, lo: int, hi: int) -> bool:
    return bisect_right(series.times, hi) - bisect_left(series.times, lo) >= _MIN_SAMPLES


def _match(
    reference: Series,
    sensor: Series,
    reference_limit: int | None,
    sensor_limit: int | None,
    lo: int,
    hi: int,
    lags: list[int],
    detail: dict,
) -> tuple[int | None, str]:
    if not _enough_samples(reference, lo, hi):
        return None, "sparse"
    times = [lo + (hi - lo) * (2 * j + 1) // (2 * _POINTS) for j in range(_POINTS)]
    target = _shape(reference, times, 0, reference_limit)
    if target is None:
        return None, "missing_or_flat"

    def score(lag: int) -> Score:
        shape = _shape(sensor, times, lag, sensor_limit)
        if shape is None:
            return None
        return fsum(x * y for x, y in zip(shape, target))

    lag, reason = _peak(*_refine(lags, score), detail=detail)
    if lag is not None and not _enough_samples(sensor, lo + lag, hi + lag):
        return None, "sparse"
    return lag, reason


def signal_pairs(
    reference: Series,
    sensor: Series,
    reference_limit: int | None,
    sensor_limit: int | None,
    max_lag: int,
) -> tuple[list[tuple[int, int]], dict]:
    """Return (reference time, local time) pairs and window diagnostics."""
    start = max(reference.times[0], sensor.times[0] + max_lag)
    end = min(reference.times[-1], sensor.times[-1] - max_lag)
    span = max(0, end - start)
    windows = min(9, len(reference.times) // 8, len(sensor.times) // 8, span // _POINTS)
    steps = min(24, max_lag)
    lags = [i * max_lag // steps for i in range(-steps, steps + 1)]
    pairs, details = [], []
    counts = Counter()
    for index in range(windows):
        lo = start + span * index // windows
        hi = start + span * (index + 1) // windows
        center = (lo + hi) // 2
        detail = {"center": seconds(center), "evaluations": 0}
        lag, reason = _match(reference, sensor, reference_limit, sensor_limit, lo, hi, lags, detail)
        if lag is not None:
            pairs.append((center, center + lag))
        counts[reason] += 1
        details.append({**detail, "outcome": reason})
    return pairs, {"windows": windows, "outcomes": dict(counts), "details": details}
