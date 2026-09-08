# ML-005B HGB COMPACT walk-forward robustness v1

Status: `CANDIDATE_MODEL_ROBUSTNESS_AUDIT`.

This CSV-only audit compares Logistic COMPACT and HGB COMPACT over exactly three
expanding UTC folds. Training begins at 2020-01-01 in each fold. Endpoints below
are exclusive; all rows sharing a kickoff timestamp stay on the same side.

| Validation year | Train end | Validation start | Validation end |
|---|---|---|---|
| 2022 | 2022-01-01 | 2022-01-01 | 2023-01-01 |
| 2023 | 2023-01-01 | 2023-01-01 | 2024-01-01 |
| 2024 | 2024-01-01 | 2024-01-01 | 2025-01-01 |

2022/2023 are retrospective development robustness folds. They are not equivalent
to an untouched final holdout: the model recipe was chosen during later development.
2024 is also development validation. **2025 remains the only final holdout**;
`final_test` records `locked=true`, `evaluated=false`, `features_read=false`.
A timestamp-only preflight rejects any input outside 2020–2024 before reading
features or targets. No random split, new data, database, provider API, dataset
rebuild, model persistence, or production policy change is involved.

## Recipes fixed before the audit

The implementation calls the ML-005A `make_hgb` and `fit_hgb` helpers directly:
`HistGradientBoostingClassifier`, loss `log_loss`, learning rate 0.05, 200
iterations, 31 maximum leaf nodes, 100 minimum samples per leaf, L2 1.0,
`early_stopping=False`, `random_state=0`, `categorical_features=None`,
`class_weight=None`. All remaining effective sklearn parameters and runtime
versions are recorded. Native NaN handling, no scaler/imputer, and the existing
single-thread fitting and H/D/A probability mapping are unchanged.

Logistic uses the exact existing ML-005A reference fitter: the baseline pipeline
and `LOGISTIC_PARAMETERS`, with train-only imputation/scaling. Both models get
identical train and validation frames and the same feature order in each fold.
Hashes and row counts are recorded. Empty folds, missing H/D/A classes, or an
all-null training feature stop the audit rather than changing the recipe.

The exact ML-004C `core_compact_coverage_v1` transformation is reused: 130 CORE
features plus 18 row-local coverage summaries, totaling 148. The full ordered
features and summary definitions are recorded. The 192 registered coverage
counts are read only to derive summaries and segment availability; statistics
values, xG, odds and injuries are not loaded. Tournament metadata is used only
for diagnostics and is excluded from model features.

The threshold **0.75 was fixed in Logistic validation before HGB**. No parameter,
class weighting, feature, threshold, calibration or ranking-N search is exposed
or performed. No tuning or repairs are allowed based on fold outcomes.

## Report semantics

Every year is reported individually, including any bad fold or quarter.
`per_fold_metrics` contains row counts, true and predicted H/D/A support, accuracy,
balanced accuracy, log loss, summed multiclass Brier, ECE, per-class precision,
recall and F1, and mean/median maximum confidence. `hgb_value` uses HGB minus
Logistic for accuracy and balanced accuracy; Logistic minus HGB for losses/ECE.
Positive improvement fields mean HGB is better.

`fixed_075` contains selected n, correct count, validation coverage, accuracy,
nominal Wilson 95% interval, mean confidence, predicted and actual H/D/A.
Coverage is a fraction. `matched_coverage` takes N from that same fold's Logistic
fixed-0.75 selection, then selects HGB top N ordered by maximum probability
descending, UTC kickoff ascending and numeric match ID ascending. It reports
both accuracies and their delta; it is a ranking diagnostic, not a new policy.

Calibration reuses seven fixed bins [0.30,0.40) through [0.90,1.00], with the last
upper endpoint included. Bin `count` means n and `calibration_gap` means accuracy
minus mean confidence. No calibration is fitted. Draw diagnostics distinguish
maximum P(D) on all rows from maximum confidence among predicted draws, and
include actual D support and predicted-D counts at 0.50, 0.60 and 0.75.

History is cold iff either prior-match count is <5; mature is its complement.
Stats history is available iff any registered stats coverage count is >0.
All segments and Q1–Q4 remain present, with overall and fixed-policy metrics;
segment/quarter coverage uses that segment/quarter as denominator. Undefined
metrics or empty-selection accuracy/intervals are null. Tournament concentration
reports represented tournaments and `top1_share`, `top5_share`, `top10_share` of
selected matches, plus per-tournament counts.

Paired correctness reuses the exact ML-005A helper: reference is Logistic,
challenger is HGB; b is Logistic correct/HGB wrong, c is the reverse. The exact
two-sided binomial p-value is a research diagnostic. Selection churn reports
intersection, union, both exclusive groups, both full selections and Jaccard,
with both models' subgroup accuracy and mean confidence. Match dependence limits
interpretation of both Wilson intervals and paired p-values.

`temporal_summary.yearly` lists factual HGB accuracy, log loss, ECE and fixed-0.75
coverage/accuracy/mean confidence. No trend model is fitted. Selected minimum and
maximum yearly accuracy are accompanied by total selected and correct-weighted
pooled accuracy, explicitly **descriptive because folds use different trained
models**. No fold is hidden by pooling.

## Execution and review

From the repository root:

```bash
.venv/bin/python -u manage.py audit_hgb_walk_forward_1x2 --settings=config.settings_test --dataset datasets/ml003b_core_train2020_2023_validation2024.csv
```

The command writes `artifacts/ml/ml005b_hgb_walk_forward_robustness.json` and prints
all requested console sections and the report path. It refuses to overwrite an
existing report; only `--dataset` and `--output` are audit-specific CLI options.
System and migration checks are disabled. The implementation delivery does not
include a full-data run or fabricated result artifact; the command above creates
the report for subsequent ChatGPT review.

Synthetic tests run real frozen model fits with database access prohibited by
`SimpleTestCase` and socket/DNS/model-persistence blockers. ML-004C and ML-005A
regression tests also exercise the reused recipes, exact tie ordering and
known-value diagnostics. No decision about production readiness, policy freeze,
or opening 2025 is made automatically.
