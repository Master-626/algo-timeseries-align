"""Exact time coordinates. Internal units are integer nanoseconds."""

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

SECOND = 1_000_000_000
UNITS = {"s": SECOND, "ms": 1_000_000, "us": 1_000, "ns": 1}
TimeInput = str | int | float
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_ISO = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2})"
    r"(?:\.([0-9]{1,9}))?(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def _numeric_ns(text: str, unit: str) -> int:
    if len(text) > 64 or not _NUMBER.fullmatch(text):
        raise ValueError(f"invalid time {text!r}")
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"invalid time {text!r}") from exc
    if not number:
        return 0
    # Bound exponents before converting to an integer ratio.
    if not -9 <= number.adjusted() <= 20:
        raise ValueError(f"time outside supported range or precision {text!r}")
    numerator, denominator = number.as_integer_ratio()
    ticks, remainder = divmod(numerator * UNITS[unit], denominator)
    if remainder or abs(ticks) >= 10**21:
        raise ValueError(f"time outside supported range or precision {text!r}")
    return ticks


def timestamp(value: TimeInput, unit: str = "s") -> int:
    text = str(value).strip()
    match = _ISO.fullmatch(text)
    if match is None:
        return _numeric_ns(text, unit)
    date, fraction, zone = match.groups()
    instant = datetime.fromisoformat(date + ("+00:00" if zone == "Z" else zone))
    delta = instant - _EPOCH
    return (delta.days * 86400 + delta.seconds) * SECOND + int((fraction or "").ljust(9, "0"))


def duration(value: TimeInput) -> int:
    text = str(value).strip()
    ticks = _numeric_ns(text, "s")
    if ticks <= 0:
        raise ValueError(f"duration must be positive, got {text!r}")
    return ticks


def seconds(ticks: int) -> str:
    whole, fraction = divmod(abs(ticks), SECOND)
    sign = "-" if ticks < 0 else ""
    return f"{sign}{whole}.{fraction:09d}".rstrip("0").rstrip(".")
