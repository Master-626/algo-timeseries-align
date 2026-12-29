"""Public CSV alignment pipeline."""

import csv
import hashlib
import json
import math
import re
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO

from .clocks import calibrate
from .sampling import METHODS, STATUSES, diagnostics, gap_limit, resample
from .series import Series, read_series
from .timebase import UNITS, TimeInput, duration, seconds, timestamp


@dataclass(frozen=True)
class Channel:
    series: Series
    method: str
    limit: int | None


def _check_outputs(sources: list[Path], output: Path, report: Path) -> None:
    for path, others in ((output, sources), (report, [*sources, output])):
        if path.exists() and not path.is_file():
            raise ValueError(f"{path.name} is not a regular file")
        for other in others:
            if path.resolve() == other.resolve() or (
                path.exists() and other.exists() and path.samefile(other)
            ):
                raise ValueError(
                    "output and report must be distinct from each other and all inputs"
                )


def _write_rows(
    stream: TextIO, channels: dict[str, Channel], grid: range, status: bool, result: dict
) -> None:
    writer = csv.writer(stream, lineterminator="\n")
    header = ["timestamp", *channels]
    if status:
        header.extend(f"{name}_status" for name in channels)
    writer.writerow(header)
    columns = [resample(c.series, grid, c.method, c.limit) for c in channels.values()]
    counts = [dict.fromkeys(STATUSES, 0) for _ in columns]
    for t, *cells in zip(grid, *columns, strict=True):
        row = [seconds(t)]
        for counter, (value, kind) in zip(counts, cells):
            counter[kind] += 1
            row.append(value)
        if status:
            row.extend(kind for _, kind in cells)
        writer.writerow(row)
    for name, counter in zip(channels, counts):
        result["sensors"][name]["counts"] = counter


def _csv_identity(path: Path) -> dict:
    """Identify the staged bytes, including the header, statuses and line endings."""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while chunk := source.read(64 * 1024):
            digest.update(chunk)
            size += len(chunk)
    return {"bytes": size, "sha256": digest.hexdigest()}


def _save(
    output: Path,
    report: Path,
    channels: dict[str, Channel],
    grid: range,
    status: bool,
    result: dict,
) -> None:
    # Close and validate both files before replacing either destination.
    with ExitStack() as cleanup, ExitStack() as files:

        def stage(path: Path) -> TextIO:
            handle = files.enter_context(
                NamedTemporaryFile(
                    mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False
                )
            )
            cleanup.callback(Path(handle.name).unlink, missing_ok=True)
            return handle

        data, summary = stage(output), stage(report)
        _write_rows(data, channels, grid, status, result)
        data.close()
        result["csv"] = _csv_identity(Path(data.name))
        json.dump(result, summary, indent=2, allow_nan=False)
        summary.write("\n")
        files.close()
        Path(data.name).replace(output)
        try:
            Path(summary.name).replace(report)
        except OSError as exc:
            raise OSError(f"CSV changed but report replacement failed — {exc}") from exc


def align_csv(
    inputs: Mapping[str, str | Path],
    *,
    step: TimeInput,
    output: str | Path = "aligned.csv",
    report: str | Path = "report.json",
    method: str = "linear",
    method_for: Mapping[str, str] | None = None,
    max_gap: TimeInput = "auto",
    gap_for: Mapping[str, TimeInput] | None = None,
    span: str = "union",
    start: TimeInput | None = None,
    end: TimeInput | None = None,
    max_rows: int = 1_000_000,
    time_unit: str = "s",
    time_column: str = "timestamp",
    value_column: str = "value",
    reference: str | None = None,
    clock: str = "correct",
    signal_lag: TimeInput | None = None,
    window: int = 7,
    threshold: float = 3.5,
    strict: bool = False,
    status: bool = False,
) -> dict:
    """Write an aligned CSV and JSON report, returning the report as a dictionary.

    Inputs map sensor names to CSV paths. Pass durations as decimal seconds.
    The first sensor is the default reference. See README.md for the schema.
    """
    if not inputs:
        raise ValueError("at least one input is required")
    for name in inputs:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name) or name == "timestamp":
            raise ValueError(f"invalid or reserved sensor name {name!r}")
        if status and f"{name}_status" in inputs:
            raise ValueError(f"status column conflicts with sensor {name}_status")
    if reference is None:
        reference = next(iter(inputs))
    method_for = method_for or {}
    max_gap = str(max_gap)
    gap_for = {k: str(v) for k, v in (gap_for or {}).items()}
    unknown = ({reference} | set(method_for) | set(gap_for)) - set(inputs)
    if unknown:
        raise ValueError(f"unknown sensor {min(unknown)!r}")
    if time_unit not in UNITS or span not in ("union", "intersection"):
        raise ValueError("invalid time unit or span")
    if len({time_column, value_column, "sync"}) < 3:
        raise ValueError("timestamp, value and sync column names must be distinct")
    if clock not in ("off", "report", "correct") or (clock == "off" and signal_lag is not None):
        raise ValueError("use clock mode report or correct for lag estimation")
    if window != 0 and (not 5 <= window <= 101 or window % 2 == 0):
        raise ValueError("window must be 0 or an odd number from 5 through 101")
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError("threshold must be finite and positive")
    if max_rows < 1:
        raise ValueError("max-rows must be positive")
    for choice in (method, *method_for.values()):
        if choice not in METHODS:
            raise ValueError(f"unknown interpolation method {choice!r}")
    for rule in (max_gap, *gap_for.values()):
        if rule not in ("auto", "none"):
            duration(rule)
    stride = duration(step)
    lag = duration(signal_lag) if signal_lag is not None else None
    output, report = Path(output), Path(report)
    _check_outputs([Path(p) for p in inputs.values()], output, report)

    series = {}
    sensors = {}
    for name, path in inputs.items():
        series[name], info = read_series(
            Path(path),
            unit=time_unit,
            time_column=time_column,
            value_column=value_column,
            use_markers=clock != "off",
            strict=strict,
        )
        sensors[name] = {"input": info}

    channels = {}
    ref = series[reference]
    ref_limit = gap_limit(ref.times, gap_for.get(reference, max_gap))
    for name, raw in series.items():
        rule = gap_for.get(name, max_gap)
        corrected, fit = calibrate(
            ref,
            raw,
            mode=clock,
            max_lag=lag,
            reference_limit=ref_limit,
            sensor_gap=rule,
        )
        limit = ref_limit if name == reference else gap_limit(corrected.times, rule)
        selected = method_for.get(name, method)
        channels[name] = Channel(corrected, selected, limit)
        check = {}
        gaps, outliers = diagnostics(corrected, limit, window, threshold, outlier_check=check)
        intervals = len(corrected.times) - 1
        sensors[name].update(
            clock=fit,
            method=selected,
            start=seconds(corrected.times[0]),
            end=seconds(corrected.times[-1]),
            gap_rule=rule,
            max_gap=seconds(limit) if limit is not None else None,
            interval_count=intervals,
            auto_gap_insufficient=rule == "auto" and intervals < 3,
            gaps=gaps,
            outlier_check=check,
            outliers=outliers,
        )

    lower, upper = (min, max) if span == "union" else (max, min)
    first = (
        lower(c.series.times[0] for c in channels.values()) if start is None else timestamp(start)
    )
    stop = upper(c.series.times[-1] for c in channels.values()) if end is None else timestamp(end)
    if first > stop:
        raise ValueError("empty timeline — check the bounds and sensor overlap")
    rows = (stop - first) // stride + 1
    if rows > max_rows:
        raise ValueError(f"timeline needs {rows} rows, exceeding max-rows {max_rows}")
    grid = range(first, stop + 1, stride)
    result = {
        "version": 2,
        "reference": reference,
        "clock_mode": clock,
        "signal_lag": seconds(lag) if lag is not None else None,
        "time_unit": time_unit,
        "window": window,
        "threshold": threshold,
        "timeline": {
            "span": span,
            "start": seconds(first),
            "end": seconds(stop),
            "last": seconds(grid[-1]),
            "step": seconds(stride),
            "rows": rows,
        },
        "sensors": sensors,
    }
    _save(output, report, channels, grid, status, result)
    return result
