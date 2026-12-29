"""Read one numeric channel, retaining input locations for diagnostics."""

import csv
import math
from dataclasses import dataclass
from pathlib import Path

from .timebase import seconds, timestamp


@dataclass(frozen=True)
class Series:
    times: list[int]
    values: list[float]
    lines: list[int]
    markers: dict[str, int]  # event ID -> index into the three parallel lists


def read_series(
    path: Path,
    *,
    unit: str,
    time_column: str,
    value_column: str,
    use_markers: bool,
    strict: bool,
) -> tuple[Series, dict]:
    samples: dict[int, tuple[float, int, str]] = {}
    issues = {"invalid": [], "duplicate": [], "backward": []}
    previous = None
    rows = 0

    def issue(kind: str, line: int, **details) -> None:
        if strict:
            reason = details.get("reason", kind)
            raise ValueError(f"{path.name} line {line} — {reason}")
        issues[kind].append({"line": line, **details})

    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, dialect="excel", strict=True)
        records = (row for row in reader if row)
        header = [col.strip() for col in next(records, [])]
        if not header or "" in header or len(set(header)) != len(header):
            raise ValueError(f"{path.name} requires a header with unique, nonempty columns")
        for column in (time_column, value_column):
            if column not in header:
                raise ValueError(f"{path.name} is missing column {column!r}")
        ti, vi = header.index(time_column), header.index(value_column)
        si = header.index("sync") if use_markers and "sync" in header else None
        for row in records:
            rows += 1
            line = reader.line_num
            if len(row) != len(header):
                issue("invalid", line, reason="wrong field count")
                continue
            try:
                time = timestamp(row[ti], unit)
            except ValueError:
                issue("invalid", line, reason="invalid timestamp")
                continue
            try:
                value = float(row[vi])
                if not math.isfinite(value):
                    raise ValueError
            except ValueError:
                issue("invalid", line, reason="invalid value")
                continue
            if previous is not None and time < previous:
                issue("backward", line, timestamp=seconds(time), previous=seconds(previous))
            if time in samples:
                issue("duplicate", line, timestamp=seconds(time), replaced_line=samples[time][1])
            samples[time] = (value, line, row[si].strip() if si is not None else "")
            previous = time

    if not samples:
        raise ValueError(f"{path.name} contains no valid samples")
    times = sorted(samples)
    values, lines, markers = [], [], {}
    for index, time in enumerate(times):
        value, line, event = samples[time]
        values.append(value)
        lines.append(line)
        if event:
            if event in markers:
                raise ValueError(f"{path.name} line {line} repeats sync ID {event!r}")
            markers[event] = index
    return Series(times, values, lines, markers), {"rows": rows, "samples": len(times), **issues}
