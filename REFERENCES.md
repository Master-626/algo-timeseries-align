# Research and design notes

On 2026-12-28, before revising the implementation, I searched GitHub for
[sensor synchronization and clock drift](https://github.com/search?q=sensor+synchronization+clock+drift&type=repositories),
[pyxdf](https://github.com/search?q=pyxdf&type=repositories) and
[multisensor time series resampling](https://github.com/search?q=multisensor+time+series+resampling&type=repositories).
I also revisited the projects identified in the earlier rounds. Search rankings can
change. The comparisons below use specific commits, checked against source files
with physical line numbers including blank lines. I read code and design notes.
I did not run these projects or use them as dependencies.

## GitHub comparisons

| Source and license file | Observed approach | Decision in sensor_align |
| --- | --- | --- |
| [pyxdf](https://github.com/xdf-modules/pyxdf/blob/6c7cc1a3fe249e2f3f61a9e5f200a5e23207265e/src/pyxdf/pyxdf.py#L944-L1009) · [BSD-2-Clause](https://github.com/xdf-modules/pyxdf/blob/6c7cc1a3fe249e2f3f61a9e5f200a5e23207265e/LICENSE) | Can split clock observations around resets and fit a robust map per segment. | Fit one constant rate per recording. Surface reversed event order before fitting and show the interval spanned by retained evidence. A reset still requires separate inputs for each session. |
| [Cosmos Curator](https://github.com/NVIDIA/cosmos-curator/blob/f9b616dd39ea8d9c5b358efe20e4bc24c55a8769/docs/curator/design/sensor-library.md?plain=1#L224-L242) · [Apache-2.0](https://github.com/NVIDIA/cosmos-curator/blob/f9b616dd39ea8d9c5b358efe20e4bc24c55a8769/LICENSE) | Its design assigns each sensor its own sampling rule on a common set of reference timestamps. | Keep grid construction independent of sensor cadence. Allow separate rules for a held state and a continuous measurement. The final grid bound here is inclusive. |
| [pandas](https://github.com/pandas-dev/pandas/blob/e398c4f39b69f77267604d3497d8a5d25175c459/pandas/core/reshape/merge.py#L650-L730) · [BSD-3-Clause](https://github.com/pandas-dev/pandas/blob/e398c4f39b69f77267604d3497d8a5d25175c459/LICENSE) | `merge_asof` accepts sorted keys, directional and nearest matches and a tolerance. | Scan forward and give the earlier observation a midpoint tie. Apply the gap limit to the whole bracketing interval, even if one endpoint is very close. |
| [xarray](https://github.com/pydata/xarray/blob/f1c1ba772c82b8568e7ab07a59c4dbd95bab60df/xarray/core/dataset.py#L7053-L7087) · [Apache-2.0](https://github.com/pydata/xarray/blob/f1c1ba772c82b8568e7ab07a59c4dbd95bab60df/LICENSE) | `interpolate_na` distinguishes a count of missing entries from a gap measured in coordinate units. | Detect outages in elapsed time. A coarse grid can miss an entire outage, so report intervals separately from empty cells. |

The [Time-Sync design](https://github.com/XP-Robotics/Time-Sync/blob/9886887155fc9a903fc687a1a167201a51d65da8/README.md#L72-L80)
describes a sliding fit from device to master time and a held-out timing check.
Here the fit is offline, in the local-on-reference direction. Its reported
residuals use the fitting data. An independent event is a useful additional
check. I did not verify a license for Time-Sync.

## Statistical choices

- [SciPy regression notes](https://github.com/scipy/scipy/blob/0f1fd4a7268b813fa2b844ca6038e4dfdf90084a/scipy/stats/_stats_mstats_common.py#L230-L246)
  describe the median of per-point median slopes and a median residual intercept.
  The capped sampling, second slope from blocks, comparison on all events,
  rejection threshold and subsequent least-squares fit are project choices.
  Properties of an uncapped estimator do not automatically carry over.
- The [NIST guide to potential outliers](https://itl.nist.gov/div898/handbook/eda/section3/eda35h.htm)
  gives the modified score and a suggested magnitude threshold of 3.5.
  Local windows, gap boundaries, the zero-spread rule and preserving flagged
  samples are choices here. The waveform search and its acceptance cutoffs
  are also local heuristics.

## Runtime references

- Python documents [CSV parsing and line numbers](https://docs.python.org/3.13/library/csv.html#csv.csvreader.line_num),
  [strict parsing](https://docs.python.org/3.13/library/csv.html#csv.Dialect.strict)
  and [ambiguity in command-line options](https://docs.python.org/3.13/library/argparse.html#arguments-containing).
  The [pipeline tests](tests/test_pipeline.py) exercise the actual dialect and argument forms.
- [Fractions](https://docs.python.org/3.13/library/fractions.html#fractions.Fraction),
  [floating-point spacing](https://docs.python.org/3.13/library/math.html#math.ulp)
  and [float limits](https://docs.python.org/3.13/library/sys.html#sys.float_info)
  inform the precision safeguards.
- [File replacement](https://docs.python.org/3.13/library/os.html#os.replace)
  applies to one destination at a time. The report uses
  [hashlib](https://docs.python.org/3.13/library/hashlib.html#hash-algorithms)
  to let readers check the associated CSV bytes.
