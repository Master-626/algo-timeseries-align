# Delivery summary

The [standard-library Python tool](sensor_align/) provides the
`python3 -m sensor_align` CLI and `align_csv` API. It aligns irregular CSV
streams with five sampling methods, per-channel gap rules, optional clock
correction and a JSON anomaly report. See the [quick start](README.md),
[synthetic example](examples/), [revision analysis](CHANGES.md),
[GitHub research](REFERENCES.md) and [pytest suite](tests/).

## Key results

- Reversed event IDs now stop clock correction and identify the conflicting
  source lines. The five-marker fixture keeps its 6 s union end.
- Both phases of the 257-event timing error recover zero drift and 193
  exact matches. The irregular +200 ppm fixture recovers its generated
  rate. Rejected timing pairs keep their sensor observations.
- The repeating waveform has seven equally scoring lags in its first
  window. All nine windows are rejected as ambiguous. On the nonperiodic
  control, all nine windows were accepted and the maximum corrected time
  error was under 56 µs.
- Report version 2 shows fit support, extrapolation, gap evidence and
  outlier test counts. Its CSV byte count and SHA-256 digest help detect
  mismatched files after an interrupted replacement.

All **130 tests passed** on Python 3.13.5. Lint and formatting checks
passed. The documented CLI reproduced both example outputs byte for byte
with site packages disabled. The aligned CSV and all earlier example
measurements are preserved. Verification used small synthetic recordings.
Field accuracy and large-file performance remain unmeasured.

## Recommended next actions

1. Use shared events distributed across each recording. Split at known
   clock resets and reserve an independent event for validation.
2. Preview with `--clock report --status`. Check conflicts, residuals,
   extrapolated tails and waveform ambiguity before applying a map.
3. Set explicit gap limits for sparse or variable-rate streams. Review
   how many observations were actually tested for outliers.
4. Update report consumers for version 2 and check the CSV digest before
   using paired outputs. File replacement still takes two separate steps.
