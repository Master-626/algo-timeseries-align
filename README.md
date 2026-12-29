# Align irregular sensor CSVs

`sensor_align` reads one numeric channel per file, estimates clocks relative
to a reference, and samples every channel on one regular grid. It writes a
CSV of values and a JSON report of timing evidence, input problems, gaps
and possible outliers. The runtime uses the Python standard library.
Use Python 3.10 or newer from this directory. Only the tests need pytest.

## Try the example

```sh
timeout 10s python3 -B -S -m sensor_align \
  examples/probe.csv examples/valve.csv examples/flow.csv \
  --step 1 --method-for valve=previous --status \
  -o aligned.csv --report report.json
```

Compare [the aligned CSV](examples/aligned.csv) and [the version 2 report](examples/report.json).
The example uses synthetic data with 11 ticks from 0 through 10 seconds.

| Sensor | What to check |
| --- | --- |
| `probe` | The reference clock. The reading of 90 at second 3 remains in the CSV and appears in the outlier list. |
| `valve` | Five of six shared events support an offset of +0.25 s and a rate error of +200 ppm. The rejected timing pair at reference second 6 still contributes a valve observation. State values use the previous reading between samples. |
| `flow` | The six-second gap from 2 to 8 leaves five empty ticks. The empty cell at second 0 is outside coverage. No full seven-sample outlier window exists. |

**For a new recording**, add `--clock report --status` to preview estimates
on the original timestamps. Inspect conflicts, rejected pairs, support and
residuals. Check a separate shared event before relying on corrected times.
The default mode applies supported corrections. Run
`timeout 5s python3 -B -S -m sensor_align --help` for the option list.

## CSV input

Give one or more UTF-8 comma-separated files as positional arguments. The
file stem names each sensor. Override it with `NAME=FILE`, for example
`pressure=examples/probe.csv`. Names must be unique, case-sensitive and
match `[A-Za-z0-9_][A-Za-z0-9_.-]*`. Reserve `timestamp` and avoid any
conflict with generated status columns.

```csv
timestamp,value,sync
0.25,0,p0
1.65028,1,
2.2504,1,p2
```

| Field | Interpretation |
| --- | --- |
| `timestamp` | Decimal seconds by default. `--time-unit s\|ms\|us\|ns` selects numeric **input** units across all files. Zoned timestamps such as `2026-01-01T08:00:00.123456789+08:00` and `2026-01-01T00:00:00Z` convert to UTC epoch seconds. |
| `value` | A finite floating-point number. Use numeric codes and `previous` or `nearest` for states. |
| `sync` | Optional case-sensitive ID for a shared physical instant. Leave the field blank on other observations. Each ID must be unique within a cleaned stream when clocks are enabled. |

Use `--time-column` and `--value-column` to rename the required fields
across all inputs. Headers must be unique and nonempty after trimming.
Extra columns are ignored. A UTF-8 byte order mark is allowed. The first
nonempty CSV record is the header. Empty records are skipped throughout.
Rows containing spaces or empty fields still count as records.

The reader uses Python's [Excel CSV dialect with strict parsing](https://docs.python.org/3.13/library/csv.html#csv.Dialect.strict).
An unterminated quoted field is fatal. A quote inside a bare field such
as `a"b` is literal, including under `--strict`. Inside a quoted field,
write `"a""b"` for the same ID. Headers and IDs are trimmed. Line numbers
identify the last physical line of a record, including any preceding blank
lines and header lines. See the [CSV tests](tests/test_pipeline.py).

By default, invalid timestamps, nonfinite or invalid values and wrong field
counts are logged and skipped. Backward times are recorded between
consecutive valid rows. The last valid observation at each timestamp wins,
then samples are sorted. `--strict` stops on the first such issue. A file
with no usable observations fails. A skipped row may leave an interval
short enough to interpolate.

## Grid, gaps and sampling

All time options use **seconds**, including when CSV units differ. Internally
timestamps and steps are integer nanoseconds. Numeric times must fit that
precision, use at most 64 characters and have magnitude below 10¹² seconds.
Pass decimal strings in the API for exact input. For negative exponents on
the CLI use `--start=-1e-9` or `--end=-1e-9`. A separate token like
`-1e-9` can look like an [option to argparse](https://docs.python.org/3.13/library/argparse.html#arguments-containing).
The longer `--start -0.000000001` also works.

| Option | Behavior |
| --- | --- |
| `--step SECONDS` | Required positive grid interval. Ticks are `start + k * step` for integers `k >= 0` through the inclusive upper bound. An off-grid end is never appended. |
| `--span union` | Default. Use the earliest first and latest last observations after any correction. |
| `--span intersection` | Use the latest first and earliest last observations. Empty bounds raise an error. |
| `--start`, `--end` | Override either bound with decimal seconds or a zoned timestamp. |
| `--max-rows` | Reject a larger grid before writing. Default 1,000,000. |
| `--method`, `--method-for NAME=METHOD` | Set the global method and optional per-sensor overrides. |
| `--max-gap`, `--gap-for NAME=LIMIT` | Set a positive duration, `auto` (default), or `none` to disable gap detection. Repeat per-sensor overrides for different sensors. |

Exact observations win. Outside coverage, every method leaves the cell
empty. An interval between observations is a gap if it **strictly exceeds**
the limit. All its interior ticks stay empty, including for held states.
An interval equal to the limit is eligible for filling.

| Method | Interior value within the gap limit |
| --- | --- |
| `linear` | Default. Interpolate by elapsed time. Severe cancellation triggers exact rational weighting of the parsed values before rounding back to float. |
| `nearest` | Closer observation, with ties going to the earlier one. |
| `previous` | Earlier observation. |
| `next` | Later observation. |
| `exact` | Empty cell with status `unmatched`. |

The automatic limit is three times the median positive interval, rounded
down to whole nanoseconds. A singleton has no automatic limit. With fewer
than three intervals this rule cannot identify an outage. At times
`0, 1, 601` the limit is 901.5 s and second 301 is filled. Use
`--max-gap 2` to leave it empty. Even with more samples, changing cadence
may require an explicit limit.

## Clock estimation

The first stream is the reference unless `--reference NAME` selects another.
Each remaining sensor is fit directly to that reference. Shared event IDs
establish correspondence. Different sample counts and rates are allowed.

| Mode | Effect |
| --- | --- |
| `--clock correct` | Default. Apply successful fits before bounds, gaps, outlier checks and sampling. Unresolved sensors keep their raw times. |
| `--clock report` | Estimate and report the same fits. Use the original times for every output channel. |
| `--clock off` | Ignore the sync column and disable estimation. Incompatible with `--signal-lag`. |

A positive offset means the local clock reads ahead at the first retained
reference time, the `pivot`. Positive drift in parts per million (ppm)
means the local clock runs faster. In seconds the equations are

```text
rate = 1 + drift_ppm / 1_000_000
local = pivot + offset_seconds + rate * (reference - pivot)
corrected = pivot + (local - pivot - offset_seconds) / rate
```

1. **Check event order.** Sort all shared IDs by reference time. Any
   non-increasing local pair stops estimation before rejection. The report
   records both source lines on both clocks for the first conflict. No
   waveform fallback runs on contradictory markers.
2. **Estimate a line.** One pair supports only an offset. Use unit rate
   and report null drift. Two or three pairs go directly to fitting. For
   four through 65, compute a [repeated median slope](REFERENCES.md#statistical-choices)
   over all pairs. Above 65, compare a slope from 65 evenly spaced indices
   with one from up to 65 contiguous blocks. Each block supplies the median
   reference time and median local delay. Every event belongs to one block.
3. **Screen when at least four pairs exist.** For each slope, estimate a
   median intercept and median absolute residual using all original pairs.
   Choose the smaller error, preferring evenly spaced indices on a tie.
   Reject errors strictly above `max(2 ns, 6 × median absolute residual)`.
   A rejected event remains a sensor observation.
4. **Refit and invert.** Fit centered least squares to the retained pairs
   with exact rational arithmetic. Require increasing retained times and
   at least three survivors when screening. Round corrected times to the
   nearest nanosecond, ties to even. A correction merging distinct samples
   raises an error.

Inspect `clock.applied` for each sensor. The CLI warns for
`inconsistent_pairs`, `insufficient_evidence` and `offset_only`. One
recording assumes a constant rate. Split recordings at known clock resets.
Both slope candidates can be biased by structured errors. The report gives
fit residuals on retained evidence. Two points give zero residual degrees
of freedom. A fit across one second can extrapolate for an hour, so the
CLI warns if either local tail exceeds the retained span of a fitted line.

### Optional waveform matching

Try `--clock report --signal-lag 0.4` only for streams measuring the same
changing waveform with the same polarity. It searches ±0.4 seconds for
sensors with **zero** shared IDs. Physical response delays can mimic clock
offsets. A repetitive signal may have equally plausible offsets one or
more periods apart.

The search uses up to nine windows where the full lag range fits. It
compares centered, normalized waveform segments at 32 points per window,
using linear interpolation within the raw gap limits. Accepted windows
need at least six real observations per stream. Up to 49 initial lags are
scored. The search subdivides the valid intervals next to each peak into
quarters, then proposes a quadratic vertex per interior peak using the
actual lag spacings. Each distinct proposal gets a measured score.

More than eight peaks or a flat winning plateau makes a window ambiguous.
The upper bound is `49 + 8 × 6 + 8 = 105` distinct lag evaluations per
window. Scores below 0.8, search edges, missing neighbors, negligible
curvature and rival peaks within 0.02 prevent acceptance. Valid runs are
separated by missing scores. Three accepted windows must survive screening.
These bounded heuristics can miss narrow peaks. The [revision notes](CHANGES.md)
explain the periodic fixture and a positive control.

## Outputs and report version 2

`-o` or `--output` defaults to `aligned.csv`. After `timestamp`, columns
follow the input order. Empty cells denote missing data. `--status` appends
one `NAME_status` column per sensor. Status is `exact`, the interpolation
method used, `outside`, `gap` or `unmatched`.

`--report` defaults to `report.json`. Timestamps, grid intervals, gap
durations, support and waveform lags use decimal strings in seconds.
The top-level `time_unit` describes numeric CSV input. Fit parameters,
residual statistics, scores and readings use JSON numbers when defined.
Screening errors and cutoffs explicitly marked `_ns` are in nanoseconds.

| Field | Interpretation |
| --- | --- |
| `timeline` | Bounds, actual last tick, step and number of rows. |
| `csv` | Byte count and SHA-256 digest of the complete output CSV. |
| `sensors.NAME.input` | Raw row and cleaned sample counts, invalid rows, duplicates and backward steps with physical line numbers. |
| `sensors.NAME.clock` | Status, source when attempted, application flag, offset, drift, pair counts, rejections and fit errors. RMSE and maximum absolute error are in local seconds. Absent fits have null offset and drift. |
| `clock.conflict` | First reversed marker pair, when present. Each entry gives reference and local times and physical lines. |
| `clock.screening` | Preliminary slope strategy, median errors by strategy and chosen cutoff, when screening ran. |
| `clock.support`, `clock.residual_dof` | First and last retained times on both clocks, raw local span, raw seconds `before` and `after`, a `long_extrapolation` flag and nominal residual degrees of freedom. Offset-only fits have a separate warning. |
| `clock.signal` | Attempted window count, outcomes and per-window details. Where evaluated, up to two highest measured peaks are shown. A plateau uses its first lag. An accepted window may later be screened out. |
| `sensors.NAME.gaps` | All excessive intervals in the output clock domain, including those skipped by a coarse grid. `interval_count` and `auto_gap_insufficient` accompany the chosen rule and limit. |
| `sensors.NAME.outlier_check` | Whether checking was enabled and how many full windows reached a center test. |
| `sensors.NAME.outliers` | Flagged observations with input line, output-domain time, value, median, median absolute deviation (MAD) and signed score. |
| `sensors.NAME.counts` | One status per grid tick, even without `--status`. Each sensor's counts sum to `timeline.rows`. |

Clock subfields in the table are relative to `sensors.NAME`. The reference
has status `reference`. Other clocks in off mode have status `disabled`.
The report omits diagnostics for stages that did not run.

### Outliers

Use full centered windows of consecutive observations within one gap-free
segment. The default `--window 7` accepts odd sizes 5 through 101, or 0 to
disable. The [modified score](https://itl.nist.gov/div898/handbook/eda/section3/eda35h.htm)
is `0.6745 × (value − median) / MAD`. Magnitude must strictly exceed
`--threshold` (default 3.5). With zero MAD, flag only a single deviation in
an otherwise constant window. Its score is null. Unrepresentably large
scores also use null. Flags preserve the original readings. Gap and
outlier checks cover the whole recording, even with narrower grid bounds.

### Check that both files match

Use distinct paths with existing parent directories. Input aliases are
rejected. Both files are staged before replacement. Each
[rename](https://docs.python.org/3.13/library/os.html#os.replace) is
separate. If the second fails, the new CSV may sit beside the old report.
The CLI returns 2 for usage, data or file errors and 0 on success, including
warnings. After an interrupted run, check the CSV bytes against the report
or regenerate both files. Identical CSVs from different runs have the same
digest.

```python
import hashlib
import json
from pathlib import Path

expected = json.loads(Path("report.json").read_text(encoding="utf-8"))["csv"]
digest = hashlib.sha256()
size = 0
with Path("aligned.csv").open("rb") as data:
    while chunk := data.read(65536):
        digest.update(chunk)
        size += len(chunk)
if expected != {"bytes": size, "sha256": digest.hexdigest()}:
    raise ValueError("CSV and report do not match")
```

## Python API and tests

```python
from sensor_align import align_csv

result = align_csv(
    {"probe": "examples/probe.csv", "valve": "examples/valve.csv"},
    step="0.5",
    method_for={"valve": "previous"},
    gap_for={"probe": 2},
    status=True,
    output="preview.csv",
    report="preview.json",
    clock="report",
)
print(result["sensors"]["valve"]["clock"]["drift_ppm"])  # 200.0
```

The API writes both files and returns the report. Use underscores in place
of option hyphens and dictionaries for per-sensor overrides. API callers
can inspect the warning conditions in the returned data.

Samples and anomaly lists stay in memory. Each stream is sorted once by
time. Median calculations sort intervals and timing residuals. With `P`
matched events, screening uses `O(P log P)` time plus up to two slope
calculations of at most 65 points each. For `N` observations, `S` sensors
and `G` ticks, a forward scan emits the CSV in `O(N + S × G)` time with
`O(S)` extra space. The byte check makes one additional sequential pass
in 64 KiB chunks. See [research notes](REFERENCES.md) for method sources.

With pytest installed, run the suite from this directory.

```sh
TMPDIR="$PWD" PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 timeout 15s python3 -B -m pytest -q -p no:cacheprovider
```
