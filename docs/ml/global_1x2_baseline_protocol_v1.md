# ML-003B — Global 1X2 CORE baseline protocol V1

Protocol: `global_1x2_baseline_protocol_v1`. Dataset: `global_api_football_v1`.
Registry: `global_api_football_feature_registry_v1`. Profile: `core_v1`, 130 features.
Model: `logistic_core_v1`; methodology: `multinomial_logistic_standardized_median_v1`.

## Scope and provenance

This is **PROVISIONAL RESEARCH RESULT**, not a final production benchmark.
Historical backfill continues backward from approximately 2019-08 toward 2008.
Earlier archive history can change Elo and other CORE features, including features
for the same target dates. Preserve the input CSV and its ML-002 export sidecar
alongside the evaluation report; reruns need the same data and library versions.
Freeze the archive and protocol before opening a final benchmark.

CORE-only establishes whether result history, venue, goals, rest and Elo carry
useful signal before adding optional statistics/xG. Selection comes exclusively
from `get_feature_profile("core_v1")`; the Elo subset is selected by registry
`group == "core_elo"` (4 features). No copied feature list, STATS/xG values,
metadata or targets enter either estimator. The full 565-column ordered CSV header
is strictly validated before pandas reads only match ID, kickoff, target_result
and the 130 selected features. This is a bounded in-memory research pipeline;
no full-dataframe preprocessing or unnecessary full copies are required.

The legacy commands `train_baseline_1x2`, `evaluate_baseline_1x2`,
`compare_baselines_1x2`, `evaluate_out_of_time_1x2` were inspected. They use local
legacy feature lists, fractional/walk-forward or separate-file test assumptions,
and in one case model persistence. They remain unchanged and are never invoked
by this service. No collector, normalization, feature generator, registry,
target, database model or migration changes are part of ML-003B.

## Time protocol and locked final test

All four CLI boundaries are required **UTC calendar dates `YYYY-MM-DD`**.
Both dates are inclusive: `--train-to 2023-12-31` means kickoffs strictly before
`2024-01-01T00:00:00Z`. Internally periods are `[from midnight, day-after-to midnight)`.
Datetime CLI inputs are rejected to avoid ambiguous inclusive instants.
Train end date must precede validation start date; gaps are allowed. Observed
train max kickoff must be strictly less than validation min kickoff. Equal
kickoffs are never divided. Rows are sorted by UTC kickoff then canonical ID.
Both periods must be nonempty and contain all H/D/A classes.

Validation is used to develop the protocol. **Final test is not opened until
ML-003B protocol freeze.** This V1 command has no `--test-*` options and rejects
any period ending on or after 2025-01-01. Changing that lock requires a separate
reviewed protocol task, not a CLI override. Out-of-period rows are ignored for
feature/label validation, preprocessing, fitting and metrics. Kickoffs across the
CSV must still be valid aware ISO timestamps so period membership is trustworthy.
Used target_result values must be H/D/A; missing/invalid labels are errors rather
than silently dropped rows. Used canonical match IDs must be positive integers
and unique across train plus validation (including exact duplicates).

## Train-only preprocessing and fixed estimators

After splitting: numeric validation → median imputer → StandardScaler →
LogisticRegression. All three `fit` operations receive **train only**.
Validation uses the fitted transforms and classifier; there is no global median.
Blank CSV cells are missing; nonnumeric and non-finite supplied values are errors.
Before fit, console and JSON report all-null and constant features, top 20
missingness rates (ties by feature name) and rows with any missing CORE feature
for each split. Any all-null train feature fails clearly; no feature is dropped.
Constants remain in the model. A validation-only all-null feature is allowed and
uses its train median. Invalid/missing/nonintegral prior-match counts fail.

Both logistic models use identical parameters:

| Parameter | Value |
|---|---|
| solver | lbfgs (multinomial for three classes) |
| C | 1.0 |
| l1_ratio | 0.0 (L2; sklearn 1.9 API) |
| max_iter | 5000 |
| tol | 0.0001 |
| class_weight | None |
| random_state | 0 (lbfgs itself is deterministic) |
| fit_intercept | True |
| warm_start | False |

Imputer is `SimpleImputer(strategy="median")`; scaler uses default centering and
unit-variance scaling. Numerical thread pools are limited to one during fit and
prediction. Library versions, explicit parameters, iterations and elapsed fit /
evaluation times are recorded. A convergence warning fails the run; the command
never silently increases iterations or tunes parameters.
No GridSearchCV, RandomizedSearchCV, C selection, weighting selection, calibration
fitting or threshold optimization. No estimator is serialized; no `.joblib` or
`models/` artifact is written.

## Comparisons and metric conventions

Four systems use the same validation rows:

- Majority: always the most frequent train label; reports accuracy, balanced
  accuracy, confusion matrix and support, with no invented probability loss.
- Frequency: constant train P(H), P(D), P(A), with argmax classification.
- Elo logistic: registry CORE Elo group with the fixed pipeline above.
- CORE logistic: all 130 CORE features with that same pipeline.

All probability matrices are explicitly reordered to **H, D, A** using estimator
`classes_`. Probability finiteness, [0,1] bounds and row sums (absolute tolerance
1e-8) are hard-validated. Argmax ties choose H, then D, then A, including train
majority ties. This rule is independent of sklearn's alphabetical class ordering.

Accuracy is fraction correct. Balanced accuracy is the unweighted mean of the
three class recalls. It is JSON null / console N/A when any actual class is absent
in a selected segment or threshold subset. Confusion matrices use actual rows
and predicted columns in H/D/A order. Support and predicted class distribution
are counts, including zeros. Multiclass log loss uses natural logarithms and
sklearn's numerical probability clipping. Labels are encoded in the explicit
H/D/A order before passing them to sklearn, avoiding implicit alphabetical order.

**Multiclass Brier = mean over rows of sum over H/D/A of
`(probability - one_hot(actual))²`.** There is no division by three or two.
Range is [0, 2]; lower is better. This convention must persist in future experiments.
Logistic outputs also include mean and median maximum probability.

CORE value fields have an explicit positive-is-better meaning:

- `accuracy_delta = CORE accuracy - Elo accuracy`
- `balanced_accuracy_delta = CORE balanced accuracy - Elo balanced accuracy`
- `log_loss_improvement = Elo log loss - CORE log loss`
- `brier_improvement = Elo Brier - CORE Brier`

## Calibration and confidence coverage

Top-label confidence is `max(P(H), P(D), P(A))`; correctness means argmax equals
the actual label. Diagnostics for both logistic models use fixed bins
[0.30,0.40), [0.40,0.50), [0.50,0.60), [0.60,0.70), [0.70,0.80), [0.80,0.90),
[0.90,1.00]. The last right edge is inclusive. Three-class confidence is at least
1/3, so these bins cover every prediction. Each bin reports count, coverage as a
fraction of validation, mean confidence, accuracy, and signed calibration gap
`accuracy - mean confidence`. Empty bins report null means/gaps and zero coverage.
**ECE = sum(bin_count / total_count × abs(bin_accuracy - bin_mean_confidence)).**
Empty bins contribute zero. No Platt, isotonic or temperature fitting occurs.

CORE confidence table uses `confidence >= threshold` for all fixed thresholds:
0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90.
Each row contains selected count, percentage coverage, accuracy, balanced accuracy
when all actual classes exist, predicted class counts, actual class support and
mean confidence. Empty selections have null metrics and zero counts.
`low_support = selected_count < 200` is a warning, never a filter.
The complete table is always returned. No best threshold is selected. The future
80% aspiration concerns selected high-confidence predictions; a few dozen matches
do not establish meaningful 80% performance or a production guarantee.

## History segments

Reuse the documented ML-002 cold-start criterion exactly: cold/limited means
`home_prior_matches < 5 OR away_prior_matches < 5`. Mature means both counts >=5;
it does not claim all 20-match venue windows are full. No hidden new criterion.
For all, mature and cold/limited validation rows, report both logistic models'
metrics and support. Empty segments have zero rows and null model metrics.

## Runbook

Create a bounded research dataset (read-only canonical database export; this
step is an operator action, not performed by the evaluation command):

```bash
.venv/bin/python manage.py build_global_dataset \
  --from 2020-01-01 --to 2024-12-31 \
  --output datasets/ml003b_core_train2020_2023_validation2024.csv
```

The existing exporter warms history from earlier canonical matches, even though
output dates are bounded. Do not use a row limit that could omit validation.
ML-002 always exports its complete schema, including optional STATS/xG columns;
ML-003B neither reads those feature values nor uses them in a model.
Check the exporter sidecar has `complete: true` before evaluation.

```bash
.venv/bin/python manage.py evaluate_global_1x2 \
  --dataset datasets/ml003b_core_train2020_2023_validation2024.csv \
  --train-from 2020-01-01 --train-to 2023-12-31 \
  --validation-from 2024-01-01 --validation-to 2024-12-31 \
  --output artifacts/ml/ml003b_core_1x2_validation.json
```

Evaluation performs no database queries or network/provider calls. Django system
and migration checks are disabled for this command. It only reads CSV and writes
a new JSON report. Existing output is never overwritten; choose a fresh path for
reruns. Reports under `artifacts/ml/` are Git-ignored. JSON uses sorted keys and
rejects NaN/Infinity; content is deterministic for identical input/runtime except
`generated_at` and elapsed timings. Runtime versions and input path are recorded.

Send ChatGPT the evaluation JSON, complete console output (including data quality,
comparison, deltas, confidence and calibration), and the dataset `.report.json`
sidecar. Do not send credentials or open/evaluate 2025 final test.

Safe verification:

```bash
.venv/bin/python manage.py test \
  tests.safe.test_global_1x2_baseline tests.safe.test_feature_registry \
  tests.safe.test_global_dataset --settings=config.settings_test
```

ML-003B uses synthetic CSV and SimpleTestCase (DB queries forbidden) with blocked
sockets/DNS; ML-002 uses isolated in-memory SQLite fixtures. No PostgreSQL or
provider quota is required.
