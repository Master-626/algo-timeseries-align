"""Command line for sensor_align."""

import argparse
import csv
import sys
from pathlib import Path

from . import align_csv
from .sampling import METHODS
from .timebase import UNITS


def _named(items: list[str], *, files: bool = False) -> dict[str, str]:
    result = {}
    for item in items:
        name, sep, value = item.partition("=")
        if files and not sep:
            name, value = Path(item).stem, item
        if not name or not value:
            raise ValueError(f"expected NAME=VALUE, got {item!r}")
        if name in result:
            raise ValueError(f"duplicate sensor name {name!r}")
        result[name] = value
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sensor_align",
        description="Align sensor CSVs on a regular time grid and write a JSON anomaly report.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "inputs", nargs="+", metavar="[NAME=]FILE", help="default name is the file stem"
    )
    parser.add_argument("-o", "--output", default="aligned.csv", help="CSV path (aligned.csv)")
    parser.add_argument("--report", default="report.json", help="JSON path (report.json)")
    parser.add_argument("--status", action="store_true", help="append a status column per sensor")
    data = parser.add_argument_group("CSV input")
    data.add_argument("--time-column", default="timestamp", help="time header (timestamp)")
    data.add_argument("--value-column", default="value", help="numeric data header (value)")
    data.add_argument("--time-unit", choices=UNITS, default="s", help="numeric CSV input unit (s)")
    data.add_argument(
        "--strict", action="store_true", help="fail on invalid, duplicate or backward rows"
    )

    grid = parser.add_argument_group("timeline and sampling")
    grid.add_argument("--step", required=True, help="positive grid interval in seconds")
    grid.add_argument("--span", choices=("union", "intersection"), default="union")
    grid.add_argument("--start", help="first tick in seconds or zoned ISO time, e.g. --start=-1e-9")
    grid.add_argument("--end", help="inclusive upper bound, e.g. --end=-1e-9")
    grid.add_argument("--max-rows", type=int, default=1_000_000, help="grid size limit (1000000)")
    grid.add_argument("--method", choices=METHODS, default="linear", help="default method (linear)")
    grid.add_argument("--method-for", action="append", default=[], metavar="NAME=METHOD")
    grid.add_argument(
        "--max-gap", default="auto", help="seconds, auto (3 × median interval) or none"
    )
    grid.add_argument("--gap-for", action="append", default=[], metavar="NAME=LIMIT")

    clock = parser.add_argument_group("clock estimation")
    clock.add_argument("--reference", metavar="NAME", help="reference clock (first sensor)")
    clock.add_argument(
        "--clock",
        choices=("correct", "report", "off"),
        default="correct",
        help="fit from shared sync IDs and correct by default",
    )
    clock.add_argument(
        "--signal-lag",
        metavar="SECONDS",
        help="search ±lag for a shared waveform when no sync IDs match",
    )
    checks = parser.add_argument_group("observed value outliers")
    checks.add_argument(
        "--window", type=int, default=7, help="odd sample count 5–101, 0 disables (7)"
    )
    checks.add_argument(
        "--threshold", type=float, default=3.5, help="modified score threshold (3.5)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        args.inputs = _named(args.inputs, files=True)
        args.method_for = _named(args.method_for)
        args.gap_for = _named(args.gap_for)
        result = align_csv(**vars(args))
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))
    print(
        f"Wrote {result['timeline']['rows']} rows to {args.output} and diagnostics to {args.report}."
    )
    for name, sensor in result["sensors"].items():
        fit = sensor["clock"]
        if fit["status"] in ("insufficient_evidence", "inconsistent_pairs", "offset_only"):
            print(f"{name} — {fit['status']}, drift unavailable", file=sys.stderr)
        elif fit["status"] == "estimated" and fit["support"]["long_extrapolation"]:
            support = fit["support"]
            print(
                f"{name} — clock extrapolation exceeds {support['local_span']} s of support "
                f"({support['before']} s before, {support['after']} s after)",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
