# ML-004B: statistics value decomposition and selection churn

Run against the existing bounded ML-003B CSV (do not rebuild it):

```bash
.venv/bin/python manage.py audit_stats_value_decomposition_1x2 --dataset datasets/ml003b_core_train2020_2023_validation2024.csv
```

The default report is `artifacts/ml/ml004b_stats_value_decomposition.json` with
status `PROVISIONAL_RESEARCH_RESULT`. Existing reports cannot be overwritten.
No model artifacts or individual predictions are written. The command skips
Django system/migration checks and accesses only the input CSV and output JSON.

TRAIN is [2020-01-01, 2024-01-01); VALIDATION is [2024-01-01, 2025-01-01).
ML-004A's timestamp-only preflight rejects out-of-range rows before feature or
target loading. The existing float64 loader preserves the same ordered rows,
target and numeric parsing. Report identities hash newline-separated match IDs
in UTC kickoff/ID order, without a trailing newline, using SHA256.

## Feature and methodology contracts

ML-002 `football.services.point_in_time` constructs rolling averages and counts
for 16 statistics, two sides, two scopes and three windows: 192 averages and
192 counts. ML-003A already assigns authoritative registry groups:

| Model | Registry selection | Features |
| --- | --- | ---: |
| CORE | existing core_v1 | 130 |
| CORE+VALUES | CORE + layer=statistics, group=statistics | 322 |
| CORE+COVERAGE | CORE + layer=statistics, group=coverage | 322 |
| CORE+FULL STATS | existing core_stats_v1 | 514 |

No suffix heuristics or new registry metadata are necessary. Both components
are disjoint, exhaust the statistics layer and retain schema order. xG, metadata
and targets are excluded. Profile membership and point-in-time semantics remain
unchanged. All four models call the exact ML-003B `fit_probabilities`: TRAIN-only
median imputation, TRAIN-only StandardScaler, fixed LogisticRegression parameters,
single-threaded numerical execution and convergence failure without tuning.

## Reading the report

Global metrics and explicit deltas cover every model. Positive log-loss, Brier
and ECE improvements mean lower error; other deltas are candidate minus CORE.
The FULL versus best single component comparison uses the better component
separately for each metric; it does not choose a model or policy. FULL versus
VALUES and FULL versus COVERAGE are also shown directly.

The sole candidate policy is max probability >= 0.75. Selection overlap, Jaccard,
intersection shares and hashed churn sets explain changes in selected accuracy.
Churn quality reports each model's accuracy on the same removed, added and
intersection rows. Upward/downward crossings equal STATS-only/CORE-only counts.
Hard-prediction transition counts cover the six off-diagonal H/D/A transitions.
Paired correctness reports b (CORE correct, alternative wrong), c (reverse),
c-b and scipy's exact two-sided binomial p-value; scipy is already installed as
part of the existing sklearn environment. These are research diagnostics, not
proof of production superiority: matches may be dependent.

Availability exactly follows ML-004A: any registered statistics coverage count
> 0. Counts must be finite, nonnegative integers. Every model has global and fixed
0.75 metrics within both availability segments. Segment coverage uses the segment
size as denominator. Empty selections use null accuracy/CI; empty unions use null
Jaccard. Balanced accuracy is null when an actual class is absent, matching
ML-003B. Use FULL's selected counts in both segments to assess support from actual
statistics history. Values alone can still reveal missingness through imputation;
this ablation cannot establish a pure causal effect of football measurements.

Draw diagnostics and probability/confidence movement are descriptive only.
Fit time includes preprocessing; evaluation time includes prediction and each
model's metrics/segments. Shared paired/churn time is separate. CSV load includes
header/date preflight. Peak RSS is the process-lifetime high-water mark.
No threshold search, class weighting, calibration fit, methodology change,
promotion or 2025 metric is performed. Archive backfill limitations remain.
