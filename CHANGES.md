# Round 3 changes

The CLI flags, defaults, public `align_csv` call, CSV layout and integer
nanosecond timeline are preserved. The JSON report advances from version
1 to **version 2**. The three clock fixtures from the review are now
[executable regressions](tests/test_pipeline.py#L228-L292). I reproduced
their original behavior before changing the corresponding algorithms and
checked the numerical comparisons against the earlier package.

## Clock results on the review fixtures

| Case | Original result | Revised result |
| --- | --- | --- |
| C1 · Five IDs, last two reversed | Dropped one timing pair, subtracted 1 s from every local sample, union ended at 5 s | `inconsistent_pairs`, warning, null offset and drift, no map. All five observations remain on their original clock and the union ends at 6 s. |
| C2 · Every fourth marker displaced, phase 0 | +258.800109 ppm, all 257 pairs retained, 0 exact local cells | 0 ppm and zero offset, 193 retained and 64 rejected timing pairs, 193 exact cells. Second 255 is exact. |
| C2 · Same displacement, phase 1 | 0 ppm, 193 retained, 193 exact cells | Same correct result. Both phases preserve all 257 observations. |
| C3 · Repeating waveform, period 270 ms | Applied +79.999253 ms despite a generated −190 ms offset and zero fit RMSE | All nine windows ambiguous. No map, null drift and original local start of −0.19 s. |

### C1 · Preserve contradictory evidence

A positive-rate affine map preserves order. Statistical rejection could
erase a contradiction if either offending pair were discarded first.
[Calibration](sensor_align/clocks.py#L129-L205) now checks every matched
ID in reference order before screening. The first reversal records both
reference/local times and both pairs of input lines under `clock.conflict`.
The CLI warns in both report and correction modes. Shared IDs take
precedence even when a waveform search was requested. The off mode skips
marker processing entirely.

### C2 · Keep bounded work while checking the sampling pattern

The fixture has 257 one-second events. Local event `i` acquires `i` ms
of delay when `i % 4 == phase`. In phase 0 the 65 evenly spaced indices
are exactly `0, 4, …, 256`. Their slope is 1.001. Even after fitting a
median intercept on all events, their median absolute error is 85 ms.
The resulting 510 ms cutoff admitted every event. Moving the error by one
index changed the sampled slope.

[The new screen](sensor_align/clocks.py#L33-L91) keeps the full repeated
median for 4–65 pairs. Above that limit it computes two candidate slopes
sequentially. The second uses `k = min(65, n // 3)` consecutive blocks,
with block `j` spanning indices `[j*n//k, (j+1)*n//k)`. Each representative
uses the median reference time and median local-minus-reference delay.
For a clean affine clock, delay is affine in reference time. Even when
delay decreases, taking its median yields the delay at the median time.
The implementation doubles both coordinates using integer sums of the two
middle entries. Half ticks survive without converting epoch timestamps to
floating point. The common factor cancels in each slope.

Both rates get a median intercept and median absolute error on the
**original** pairs. In phase 0 at most one entry in each three- or
four-event block has a displaced delay. The median delay is zero throughout,
so the second candidate scores zero and wins. Its 2 ns floor rejects the
64 nonzero displacements. In phase 1 both scores are zero and the first
candidate wins the tie. Only original retained events enter the final
least-squares fit. The bound on directed pair slopes is `2 × 65 × 64`
regardless of recording length. Scoring and sorting still depend on the
number of events.

The [irregular epoch test](tests/test_clocks.py#L154-L189) exercises
65, 66 and 257 pairs with a real +200 ppm drift and +0.5 ms offset. For
257 pairs the preliminary block candidate has about 81 µs median error.
The final retained fit recovers +200 ppm with zero RMSE. Preliminary
screening quality and final residuals therefore have separate fields.
Clustered errors could bias both candidates. These fixtures establish
no general bound on the fraction of corrupt events the method tolerates.

### C3 · Compare measured peaks at comparable resolution

The review waveform repeats every nine 30 ms samples. At a search
radius of 960 ms the first pass is spaced 40 ms apart. In the first
window +80 ms scores 1.0 and −200 ms scores about 0.970235. That
difference exceeds the 0.02 ambiguity margin. After refinement I measured
seven unit-score lags in milliseconds, within floating-point precision.

```text
−730   −460   −190   +80   +350   +620   +890
```

Adding a whole period preserves waveform shape. Consistently selecting
the wrong cycle in every window can therefore give zero line-fit error.

[The revised search](sensor_align/signal.py#L45-L140) separates valid
score runs, merges plateaus and includes run edges as potential rivals.
It quarters each available interval adjoining a peak and finds peaks
again. For a strict interior peak it computes a concave quadratic from
the two secant slopes using actual left and right lag distances. A rounded
vertex inside the bracket supplies a proposed lag. The search measures
the waveform there and reranks the merged observations. A missing score
breaks the bracket. A flat winner or more than eight peaks stops the
window as ambiguous.

The [search tests](tests/test_clocks.py#L204-L251) cover unequal spacings,
a worse or missing vertex, boundaries, plateaus and the evaluation cap.
Eight peaks can use all 105 evaluations. Nine initial peaks cause
abstention after 49. On the [nonperiodic positive control](tests/test_clocks.py#L100-L113)
all nine windows survived. The estimate was −993.97 ppm for a generated
−1000 ppm and the maximum corrected time error was 55,499 ns on the
tested interpreter. Narrow peaks between sampled lags remain a risk.
Physical delays are indistinguishable from clock offsets using this
waveform model alone.

## Other correctness changes

- **D1 · Numerical precision.** [Linear sampling](sensor_align/sampling.py)
  detects severe cancellation within eight floating-point spacings of the
  larger weighted term. It recomputes using integer distances and exact
  fractions of the parsed values. The reviewed crossing now gives 0 in
  either direction. A nearby nonzero result gives 4/3, so the fix does
  not force small values to zero. Very small same-sign operands also use
  exact weights. For tiny outlier deviations the calculation divides by
  MAD before multiplication. The [scaled five-point case](tests/test_sampling.py#L137-L162)
  again flags line 4 with magnitude approximately 3.70975. Equality at
  the threshold remains unflagged.
- **D2 · CSV and CLI contract.** [CSV reading](sensor_align/series.py)
  skips empty records before the header and in the data while preserving
  physical line numbers. [Tests](tests/test_pipeline.py#L317-L366) cover
  blank-only files, literal quotes in bare fields, unclosed quoted fields
  and equivalent negative bounds. Help and the README show
  `--start=-1e-9` for negative exponential notation.

## Report migration and operational limits

- **M1 · Fit support.** `clock.support` describes the first and last
  retained pairs in both time domains. Local tails use raw observations,
  independent of output bounds. The [two-event example](tests/test_pipeline.py#L294-L314)
  gives +1000 ppm, zero residual degrees of freedom, a 1.001 s local span
  and 3598.999 s of trailing extrapolation. Both report and correction
  modes warn. The estimate remains available. The same two measurements
  could also arise from a 1 ms error on the second marker.
- **M2 · Check coverage.** Each channel reports interval count,
  insufficient evidence for automatic gaps, outlier enablement and tested
  centers. With two positive intervals `a <= b`, the automatic threshold
  before rounding is `1.5 × (a + b) > b`. Even after flooring it cannot
  fall below integer `b`. The [sparse example](tests/test_pipeline.py#L369-L398)
  retains its automatic fill and demonstrates how a 2 s limit blanks it.
  The example has 5, 2 and 0 tested centers for probe, valve and flow.
- **M3 · File pairing.** The [writer](sensor_align/alignment.py#L63-L105)
  closes the staged CSV, reads it in 64 KiB chunks and records `csv.bytes`
  and `csv.sha256` before serializing the report. The
  [second-replacement test](tests/test_pipeline.py#L414-L439) forces a
  failure with an existing report and a new CSV of equal length. It verifies
  exit code 2, a specific warning, cleanup and digest mismatch. The two
  replacements remain separate. A digest cannot distinguish two runs
  with identical CSV bytes.
- **M4 · Research.** [REFERENCES.md](REFERENCES.md) records GitHub searches,
  commit permalinks, verified source line ranges and license links.
  It distinguishes external methods from the choices tested here.

Existing JSON measurements in the three-sensor example are unchanged.
Consumers that validate an exact schema should accept version 2 and its
additional diagnostics. The CSV is byte-for-byte identical to the earlier
example. See the [README](README.md) for the updated report fields and
a runnable file check.

## Verification

The [test suite](tests/) includes the original 86 cases and 44 additional
cases. All 130 passed on Python 3.13.5. The documented CLI regenerated both
version 2 example files byte for byte with site packages disabled. The API
preview and the CSV verification snippet also passed. A recursive comparison
confirmed that every original example report value except the schema
version was preserved. These are small synthetic tests. Field accuracy,
throughput and other interpreter versions remain unmeasured.
