# ML-004A — Incremental API-Football statistics value

Protocol: `core_vs_stats_experiment_v1`. Status: `PROVISIONAL_RESEARCH_RESULT`.
This experiment isolates the value of an information layer: normalized pre-match
API-Football statistics history added to the unchanged CORE feature layer.
Results remain provisional while historical archive backfill continues. No result
on the real dataset is claimed by the implementation or its synthetic tests.

## Fixed protocol

Use the existing `datasets/ml003b_core_train2020_2023_validation2024.csv`.
Do not rebuild the dataset. Expected reference sizes are 538,503 TRAIN and
169,809 VALIDATION rows; the report records actual sizes and ordered ID hashes.
Preserve the CSV and its exporter sidecar with the report. Check the existing
sidecar for export completeness before interpreting results.

- TRAIN: `[2020-01-01T00:00:00Z, 2024-01-01T00:00:00Z)`.
- VALIDATION: `[2024-01-01T00:00:00Z, 2025-01-01T00:00:00Z)`.
- `get_feature_profile("core_v1")`: 130 features.
- `get_feature_profile("core_stats_v1")`: 514 features, including 384 statistics
  layer features (192 measurements and 192 registered coverage counts).

Only ML-003A registry declarations determine membership and feature order. Runtime
checks reject membership/count/role/layer inconsistencies. No xG, metadata, target,
new availability feature, feature selection, pruning, PCA or hyperparameter tuning.
The complete predefined statistics layer is evaluated.

Both models call ML-003B `global_1x2_baseline.fit_probabilities` exactly once on the
same TRAIN and VALIDATION DataFrames. The existing pipeline is median imputation,
StandardScaler, LogisticRegression. All three fits receive TRAIN only. The fixed
`LOGISTIC_PARAMETERS` are reused directly: lbfgs, C=1, l1_ratio=0, max_iter=5000,
tol=1e-4, class_weight=None, random_state=0, fit_intercept=True, warm_start=False.
Convergence failure stops the experiment; it never triggers tuning. No validation
retraining or calibration fitting. Estimators are discarded, never serialized.

The command disables Django system/migration checks and performs no DB access or
network requests. No collector, normalization, point-in-time, target, registry,
model artifact or migration changes are involved.

## CSV and holdout protection

All four optional CLI date arguments have the fixed values above (inclusive
calendar end dates on the CLI). Any different period is rejected before loading.
There is no threshold, model parameter, profile-selection or holdout option.
2025 remains locked.

The complete ML-002 header is validated, then a timestamp-only preflight checks
that every kickoff is timezone-aware and lies in 2020–2024 UTC. A CSV containing
any out-of-period row is rejected **before feature or target values are loaded**.
This stricter bounded-input rule also rejects pre-2020 rows rather than silently
ignoring them. Discovering an out-of-period row requires reading its timestamp
metadata; no 2025 feature/target values are loaded or evaluated.

Then only match_id, start_timestamp, target_result and the 514 registry features
are loaded. The opt-in compact loader in ML-003B parses strings in 10,000-row
chunks and uses the identical `pd.to_numeric` conversion into float64. Keeping
float64 avoids rounding changes to the reference methodology. The existing
ML-003B/003C loading defaults remain unchanged. Regression tests assert exact
CORE matrix, probability and confidence-table equality between loading paths.

This remains an in-memory experiment. Numeric data alone are about 2.7 GiB for
708,312 × 514 float64 values; split construction and sklearn transformations need
additional memory. Chunking bounds transient string storage, not total fit memory.
The report records CSV load time (including preflight), preprocessing/fit time
per model, prediction/metric time, shared diagnostics time, total evaluation time,
wall time, library versions and process lifetime peak RSS when available.

## Missingness and availability

Statistics are optional. Missing measurement history never excludes a row.
Imputation medians and scaler parameters are learned only from TRAIN. Constants
remain in the model. Any completely null TRAIN feature stops before either fit,
with feature names and console statistics missingness diagnostics; no feature is
silently removed. A validation-only null measurement is allowed and uses TRAIN's
median. Output JSON is written only after successful completion.

TRAIN and VALIDATION each report rows with any missing statistics-layer feature,
rows with all statistics measurements unavailable, the top 30 per-feature missing
fractions (ties ordered by name), all-null features and constant features. The
extra `rows_with_all_stats_features_null` distinguishes literal nullness across
all 384 columns from measurement unavailability: coverage counts remain zero
when measurement history is absent. Counts are registered nonnegative integers;
missing, negative or fractional counts fail as a data-contract error.

History maturity reuses ML-003B exactly: cold/limited iff either team's prior-match
count is below five; mature is the complement. Statistics history is available
iff **any** registered statistics coverage count is positive; unavailable iff all
192 counts are zero. This indicates existence of any observation, not full
coverage or both-team completeness. No subjective coverage cutoff is introduced.
Both models are reported within these fixed segments.

## Metrics and interpretation

Global metrics use ML-003B helpers: accuracy, balanced accuracy, natural-log loss,
multiclass Brier, ECE and mean/median maximum probability. Brier is the mean sum
of squared H/D/A errors without division by three; range [0,2]. Confusion matrices
have actual rows and predicted columns in H/D/A order. Balanced accuracy is null
when any actual class is absent in a subset. Per-class precision is null when
there are no predictions of that class; predicted counts and actual supports
always include H/D/A. Both models have global class diagnostics so HOME, DRAW and
AWAY behavior can be compared; the fixed candidate composition is also reported.

Global deltas are STATS minus CORE for accuracy and balanced accuracy. Log-loss
and Brier improvements are CORE minus STATS: positive improvement favors STATS.
ECE delta is STATS minus CORE: negative favors STATS. Candidate policy count,
coverage and accuracy deltas are STATS minus CORE. Coverage is a fraction except
`confidence_thresholds.coverage_percent`, which is a percentage.

The complete STATS confidence table uses exactly 0.40, 0.45, 0.50, 0.55, 0.60,
0.65, 0.70, 0.75, 0.80, 0.85, 0.90. These are descriptive diagnostics; no best
threshold is selected. Low support means n < 200 and never filters observations.

The candidate threshold **0.75 was fixed before ML-004A** following ML-003B/C.
Each model selects its own rows using maximum probability >=0.75. The policy
comparison reports counts, coverage, accuracy, mean confidence and nominal Wilson
95% intervals. The reference expectation is CORE n=12,401, coverage≈7.303%,
accuracy≈0.8017; differences should be reviewed, never used to tune this run.
Wilson intervals assume binomial observations and do not account for dependence
between football matches. Empty selections have null accuracy/confidence/CI.

The two same-selection diagnostics evaluate both models on precisely the
CORE-selected IDs and, separately, on precisely the STATS-selected IDs. Each
selection and each model entry carries the same count and SHA256 of newline-
separated decimal match IDs, without a trailing newline, ordered by UTC kickoff
then ID. These separate classification changes from selection changes; neither
is used for model selection. TRAIN/VALIDATION ID hashes use the same convention.

ECE retains ML-003B bins [0.30,0.40), …, [0.90,1.00], last edge inclusive, weighted
by bin size times absolute accuracy-minus-confidence gap. There is no Platt,
isotonic or temperature fitting. Both models report fixed confidence bands
[0.75,0.80), [0.80,0.85), [0.85,0.90), [0.90,1.00] with n, accuracy, mean
confidence, signed calibration gap and Wilson intervals for descriptive comparison.
A negative calibration gap means overconfidence. There is no deployment decision
or final-holdout claim in this report.

## Run and verify

Run only against the existing bounded CSV:

```bash
.venv/bin/python manage.py compare_global_feature_profiles_1x2 \
  --dataset datasets/ml003b_core_train2020_2023_validation2024.csv \
  --output artifacts/ml/ml004a_core_vs_stats_validation.json
```

The default boundaries enforce the exact TRAIN/VALIDATION periods. The command
prints the compact comparison and writes a new strict JSON report; existing
reports are never overwritten. It does not create another dataset or model.

Safe deterministic verification (synthetic CSV, SimpleTestCase forbids DB queries,
network sockets/DNS and estimator persistence blocked):

```bash
.venv/bin/python manage.py test \
  tests.safe.test_core_vs_stats tests.safe.test_global_1x2_baseline \
  tests.safe.test_high_confidence_policy_audit tests.safe.test_feature_registry \
  --settings=config.settings_test
```
