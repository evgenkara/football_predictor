# ML-007C — BTTS and Over/Under 2.5 temporal robustness

Run offline from the repository root:

```bash
.venv/bin/python -m scripts.run_ml007c --test
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 .venv/bin/python -m scripts.run_ml007c
```

The runner blocks network, PostgreSQL/Django connections and dotenv loading,
using the same dummy-backend initialization as ML-007B. No production settings,
raw fixtures, scores, odds, model persistence or serving changes are involved.
The output is `artifacts/ml/ml007c_multi_market_walk_forward.json`. Existing
outputs are refused. No prediction CSVs are needed.

## Protocol fixed before results

Use only the supplied 2020–2024 feature CSV and ML-007A4 target sidecar. SHA256
values must agree with both the committed ML-007B artifact and ML-007A4 audit.
The registry, full ordered feature identities, exact compact definitions/hash,
model parameters, population identity and unavailable accounting must agree.
Counts come from the verified audit/sidecar rather than approximate task counts.
Both files undergo identity-only date scans **before target columns are read**.
Kickoffs outside `[2020-01-01, 2025-01-01)` fail. Neither score columns nor raw
provenance columns are requested. Fold selection and fitting repeat date guards
before label access, prediction or diagnostics. **2025 UNTOUCHED.**

Eligibility and the strict ordered match/kickoff/provider join reuse ML-007B.
The unchanged row-local compact recipe produces 148 features: 130 `core_v1`
features plus 18 ML-004C coverage summaries. Features are read in 10,000-row
chunks into one eligible, chronologically sorted matrix. Each fold gets a new
estimator. No feature selection, tuning or calibration fitting occurs.

| Validation year | Training interval | Validation interval |
|---|---|---|
| 2022 | [2020-01-01, 2022-01-01) | [2022-01-01, 2023-01-01) |
| 2023 | [2020-01-01, 2023-01-01) | [2023-01-01, 2024-01-01) |
| 2024 | [2020-01-01, 2024-01-01) | [2024-01-01, 2025-01-01) |

Each market/fold evaluates PRIOR, LOGISTIC COMPACT, HGB CORE and HGB COMPACT.
PRIOR uses the training positive rate. Logistic reuses the exact ML-007B
train-only median imputer, StandardScaler and fixed LogisticRegression pipeline.
HGB reuses ML-005A/ML-007B: log_loss, learning_rate=.05, max_iter=200,
max_leaf_nodes=31, min_samples_leaf=100, l2_regularization=1,
early_stopping=False, random_state=0. HGB retains native NaN handling. All-null
training columns and logistic nonconvergence fail without parameter changes.
Fit/predict run with one thread. Later folds may train on earlier validation
rows, as required by expanding-window evaluation; earlier fits cannot see them.

## Diagnostics and fixed descriptive rules

Metrics reuse ML-007B: accuracy, balanced accuracy, log loss, binary Brier,
ROC-AUC, non-interpolated average precision (PR-AUC) and ECE. Probability quality
is primary. Drift is mean predicted positive probability minus validation
positive rate, alongside train/validation base rates. ECE uses ten fixed 0.10
positive-probability bins, `[lower, upper)` with 1 included in the final bin.
Empty bins remain null. Maximum calibration gap considers only bins with
**n >= 100**, a fixed descriptive support rule declared before results.

Confidence is `max(p, 1-p)`; hard predictions use `p >= .5`. Fixed thresholds are
.55, .60, .65, .70, .75, .80, .85, .90, with counts, coverage, accuracy, Wilson
95% intervals, confidence and predicted direction shares. Top fractions are
1%, 2%, 5%, 10%, 20%, rounded upward; ties use descending confidence, ascending
UTC kickoff, then ascending numeric match ID. No threshold is selected.

Cross-year tables for all fitted models retain >=.65/.70/.75/.80 and top 5%/10%,
even when empty. Fixed flags: tiny selection means **n < 100**; large accuracy
instability means a cross-year range **>= .10**; systematic overconfidence means
confidence minus accuracy **>= .05 in all three years**, each with n >= 100.
These are descriptive flags, not significance tests or trading policies.

Deltas are HGB COMPACT minus LOGISTIC COMPACT, or HGB COMPACT minus HGB CORE.
Negative log loss/Brier/ECE and positive accuracy/balanced accuracy/AUC deltas
favor COMPACT HGB. Exact ties are separate from wins and losses. Ranking
comparisons use independently selected but matched fixed top fractions.
Paired correctness covers the entire validation set: both correct, both wrong,
Logistic-only correct, HGB-only correct, plus same/changed predictions.
No McNemar significance claim is necessary.

Mean and validation-count-weighted yearly deltas are labelled
**DESCRIPTIVE WALK-FORWARD AGGREGATE**. They are not one independent model,
one holdout, pooled AUC/ECE or a final generalization estimate.

## Predeclared research assessment

A conservative sufficient screen for ROBUST_DEVELOPMENT_CHALLENGER requires
HGB COMPACT to beat Logistic COMPACT on log loss, Brier and ROC-AUC in all three
years, improve top-5% accuracy in at least two years, have ECE <= .02 in every
year, and beat the prior on both proper scores in every year. No composite
score is used. Failure to beat the prior in any year, or zero wins on all three
primary comparison metrics, yields NOT_ROBUST; other cases yield
MIXED_TEMPORAL_EVIDENCE. Confidence caveats remain visible alongside the screen.
The .02 screen is a fixed research criterion, not a tuned calibration target.

Prefer COMPACT only with all-year log loss/Brier/ROC-AUC wins over CORE and
non-worse mean ECE. Prefer CORE under the reverse evidence. Otherwise use
CORE_COMPACT_DIFFERENCE_INCONCLUSIVE; a 2024-only win is insufficient.
These deliberately conservative descriptive profile rules do not establish
statistical equivalence or economic materiality.

READY_FOR_VALUE_LAYER_RESEARCH requires the robust market verdict. It authorizes
only a future strictly point-in-time bookmaker comparison audit; it establishes
no profitability, EV, ROI, production freeze or threshold. BTTS and OVER_2_5 are
correlated and are not combined assuming independence. Frozen 1X2 V1 and .75
policy remain untouched.

## Reproducibility and validation

The artifact records input/audit/reference hashes, recipe/profile identities,
target registry, full parameters, exact fold boundaries/counts/ordered ID hashes,
training/validation extrema, parent Git HEAD, library versions and random seed.
The committed 2024 metrics must reproduce ML-007B within 1e-10 for all four
models and all seven comparison metrics. The artifact's Git HEAD identifies the
source baseline; the encompassing implementation commit is recorded by Git,
avoiding a self-referential hash.

JSON serialization is deterministic (sorted keys, no NaN). Actual runtime,
per-model fit/predict timings and peak RSS are operational measurements and vary
between executions. Repeated synthetic full-run tests compare the scientific
payload after excluding only these operational fields. Peak RSS is process-wide
Linux ru_maxrss converted from KiB to MiB. Total runtime ends before JSON output.

Safe tests run ML-007A through ML-007B regressions together with exact fold,
future/2025 guard, train-only real-estimator spies, metric/bin/ranking/paired
counts, profile comparisons, robustness, offline and deterministic-output tests.
The archive/backfill warning inherited from ML-007B remains applicable.

## Walk-forward findings

All verified counts match the expected safe-target population.

| Year | Train | Validation |
|---|---:|---:|
| 2022 | 217,711 | 152,306 |
| 2023 | 370,017 | 161,653 |
| 2024 | 531,670 | 167,331 |

The source contains 708,312 rows; 699,001 are eligible and 9,311 are excluded.
The three unresolved-kickoff quarantine rows remain excluded. 2025 UNTOUCHED.

### BTTS

| Year | Model | Accuracy | Log loss | Brier | ROC-AUC | ECE |
|---|---|---:|---:|---:|---:|---:|
| 2022 | prior | 0.507905 | 0.693057 | 0.249955 | 0.500000 | 0.004201 |
| 2022 | logistic_compact | 0.549552 | 0.686312 | 0.246585 | 0.567707 | 0.007565 |
| 2022 | hgb_core | 0.550648 | 0.684856 | 0.245892 | 0.571837 | 0.002074 |
| 2022 | hgb_compact | 0.550083 | 0.685066 | 0.245994 | 0.571326 | 0.005814 |
| 2023 | prior | 0.514540 | 0.692890 | 0.249872 | 0.500000 | 0.009107 |
| 2023 | logistic_compact | 0.551440 | 0.685530 | 0.246201 | 0.570430 | 0.007557 |
| 2023 | hgb_core | 0.555529 | 0.683478 | 0.245216 | 0.576800 | 0.004342 |
| 2023 | hgb_compact | 0.555659 | 0.683486 | 0.245219 | 0.576818 | 0.004621 |
| 2024 | prior | 0.512398 | 0.692875 | 0.249864 | 0.500000 | 0.004195 |
| 2024 | logistic_compact | 0.555581 | 0.684287 | 0.245576 | 0.576761 | 0.007107 |
| 2024 | hgb_core | 0.559358 | 0.682148 | 0.244562 | 0.582704 | 0.003714 |
| 2024 | hgb_compact | 0.559585 | 0.682025 | 0.244501 | 0.583193 | 0.003865 |

Market verdict: **ROBUST_DEVELOPMENT_CHALLENGER**.
Feature-profile verdict: **CORE_COMPACT_DIFFERENCE_INCONCLUSIVE**.
Value-layer readiness: **READY_FOR_VALUE_LAYER_RESEARCH**.

**HGB COMPACT versus Logistic COMPACT**

| Metric | COMPACT HGB wins | Losing years | Mean delta | Validation-n-weighted delta |
|---|---:|---|---:|---:|
| accuracy | 3/3 | None | +0.002918 | +0.002977 |
| balanced_accuracy | 3/3 | None | +0.003752 | +0.003814 |
| log_loss | 3/3 | None | -0.001851 | -0.001867 |
| brier | 3/3 | None | -0.000882 | -0.000890 |
| roc_auc | 3/3 | None | +0.005480 | +0.005527 |
| pr_auc | 3/3 | None | +0.008711 | +0.008750 |
| ece | 3/3 | None | -0.002643 | -0.002667 |

Mean/weighted deltas: **DESCRIPTIVE WALK-FORWARD AGGREGATE**; not a final holdout estimate.
Matched top-fraction accuracy wins: top 1%: 3/3, top 2%: 3/3, top 5%: 3/3, top 10%: 3/3, top 20%: 3/3.

**HGB COMPACT versus HGB CORE**

| Metric | COMPACT HGB wins | Losing years | Mean delta | Validation-n-weighted delta |
|---|---:|---|---:|---:|
| accuracy | 2/3 | 2022 | -0.000069 | -0.000056 |
| balanced_accuracy | 2/3 | 2022 | +0.000161 | +0.000168 |
| log_loss | 1/3 | 2022, 2023 | +0.000032 | +0.000027 |
| brier | 1/3 | 2022, 2023 | +0.000015 | +0.000012 |
| roc_auc | 2/3 | 2022 | -0.000001 | +0.000014 |
| pr_auc | 1/3 | 2022, 2023 | -0.000177 | -0.000164 |
| ece | 0/3 | 2022, 2023, 2024 | +0.001390 | +0.001330 |

Mean/weighted deltas: **DESCRIPTIVE WALK-FORWARD AGGREGATE**; not a final holdout estimate.
Matched top-fraction accuracy wins: top 1%: 0/3, top 2%: 1/3, top 5%: 2/3, top 10%: 1/3, top 20%: 0/3.

**HGB COMPACT calibration drift**

| Year | Train positive rate | Validation positive rate | Mean prediction | Prediction minus observed | ECE | Max bin gap (n >= 100) |
|---|---:|---:|---:|---:|---:|---:|
| 2022 | 0.503704 | 0.507905 | 0.502097 | -0.005808 | 0.005814 | 0.022153 |
| 2023 | 0.505434 | 0.514540 | 0.509989 | -0.004552 | 0.004621 | 0.012718 |
| 2024 | 0.508202 | 0.512398 | 0.513378 | 0.000980 | 0.003865 | 0.065184 |

**HGB COMPACT confidence across every year**

| Selection | Year | n | Coverage | Accuracy | Wilson 95% | Mean confidence | Positive prediction share | Tiny n |
|---|---|---:|---:|---:|---|---:|---:|---|
| >=0.65 | 2022 | 2,698 | 1.77% | 66.20% | 64.39%–67.96% | 67.72% | 49.26% | False |
| >=0.65 | 2023 | 3,306 | 2.05% | 68.24% | 66.63%–69.80% | 67.27% | 67.06% | False |
| >=0.65 | 2024 | 4,553 | 2.72% | 69.23% | 67.87%–70.55% | 67.34% | 78.63% | False |
| >=0.70 | 2022 | 412 | 0.27% | 72.82% | 68.32%–76.89% | 74.76% | 2.18% | False |
| >=0.70 | 2023 | 329 | 0.20% | 74.77% | 69.81%–79.16% | 73.58% | 11.55% | False |
| >=0.70 | 2024 | 417 | 0.25% | 75.54% | 71.19%–79.42% | 73.45% | 24.22% | False |
| >=0.75 | 2022 | 156 | 0.10% | 76.28% | 69.03%–82.27% | 79.32% | 0.00% | False |
| >=0.75 | 2023 | 93 | 0.06% | 84.95% | 76.30%–90.82% | 78.22% | 0.00% | True |
| >=0.75 | 2024 | 108 | 0.06% | 81.48% | 73.12%–87.68% | 78.75% | 0.00% | False |
| >=0.80 | 2022 | 54 | 0.04% | 83.33% | 71.26%–90.98% | 83.17% | 0.00% | True |
| >=0.80 | 2023 | 17 | 0.01% | 94.12% | 73.02%–98.95% | 82.76% | 0.00% | True |
| >=0.80 | 2024 | 32 | 0.02% | 87.50% | 71.93%–95.03% | 82.56% | 0.00% | True |
| top 5% | 2022 | 7,616 | 5.00% | 65.19% | 64.11%–66.25% | 65.06% | 62.01% | False |
| top 5% | 2023 | 8,083 | 5.00% | 66.19% | 65.15%–67.21% | 65.20% | 73.25% | False |
| top 5% | 2024 | 8,367 | 5.00% | 67.22% | 66.20%–68.21% | 65.88% | 80.36% | False |
| top 10% | 2022 | 15,231 | 10.00% | 63.23% | 62.46%–63.99% | 63.27% | 62.21% | False |
| top 10% | 2023 | 16,166 | 10.00% | 64.03% | 63.29%–64.77% | 63.44% | 72.57% | False |
| top 10% | 2024 | 16,734 | 10.00% | 64.96% | 64.24%–65.68% | 64.04% | 77.58% | False |

Fixed-rule instability/absence/overconfidence flags: >=0.80: accuracy range 10.78%.
Small samples and predicted-direction concentration remain visible; no threshold is selected.

**Paired hard predictions: Logistic COMPACT versus HGB COMPACT**

| Year | Same | Changed | Changed share | Both correct | Both wrong | Logistic only correct | HGB only correct |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2022 | 125323 | 26983 | 17.72% | 70249 | 55074 | 13451 | 13532 |
| 2023 | 137387 | 24266 | 15.01% | 77350 | 60037 | 11792 | 12474 |
| 2024 | 144267 | 23064 | 13.78% | 81769 | 62498 | 11197 | 11867 |

2024 reproduces committed ML-007B within 1e-10 for every comparison metric and all four models.

### OVER_2_5

| Year | Model | Accuracy | Log loss | Brier | ROC-AUC | ECE |
|---|---|---:|---:|---:|---:|---:|
| 2022 | prior | 0.537799 | 0.690574 | 0.248714 | 0.500000 | 0.011960 |
| 2022 | logistic_compact | 0.599392 | 0.663885 | 0.235679 | 0.632410 | 0.013941 |
| 2022 | hgb_core | 0.598683 | 0.662754 | 0.235245 | 0.632814 | 0.003431 |
| 2022 | hgb_compact | 0.599057 | 0.662539 | 0.235146 | 0.633350 | 0.004052 |
| 2023 | prior | 0.542322 | 0.689829 | 0.248342 | 0.500000 | 0.011560 |
| 2023 | logistic_compact | 0.601789 | 0.662493 | 0.235046 | 0.633371 | 0.012593 |
| 2023 | hgb_core | 0.603076 | 0.661029 | 0.234445 | 0.635053 | 0.005745 |
| 2023 | hgb_compact | 0.603206 | 0.660716 | 0.234297 | 0.635806 | 0.005124 |
| 2024 | prior | 0.543808 | 0.689487 | 0.248172 | 0.500000 | 0.009531 |
| 2024 | logistic_compact | 0.604024 | 0.659170 | 0.233495 | 0.639921 | 0.010119 |
| 2024 | hgb_core | 0.606588 | 0.657437 | 0.232782 | 0.642367 | 0.006951 |
| 2024 | hgb_compact | 0.606349 | 0.657149 | 0.232648 | 0.643044 | 0.007728 |

Market verdict: **ROBUST_DEVELOPMENT_CHALLENGER**.
Feature-profile verdict: **CORE_COMPACT_DIFFERENCE_INCONCLUSIVE**.
Value-layer readiness: **READY_FOR_VALUE_LAYER_RESEARCH**.

**HGB COMPACT versus Logistic COMPACT**

| Metric | COMPACT HGB wins | Losing years | Mean delta | Validation-n-weighted delta |
|---|---:|---|---:|---:|
| accuracy | 2/3 | 2022 | +0.001135 | +0.001178 |
| balanced_accuracy | 2/3 | 2022 | +0.000235 | +0.000291 |
| log_loss | 3/3 | None | -0.001715 | -0.001726 |
| brier | 3/3 | None | -0.000710 | -0.000715 |
| roc_auc | 3/3 | None | +0.002166 | +0.002201 |
| pr_auc | 3/3 | None | +0.003797 | +0.003825 |
| ece | 3/3 | None | -0.006583 | -0.006469 |

Mean/weighted deltas: **DESCRIPTIVE WALK-FORWARD AGGREGATE**; not a final holdout estimate.
Matched top-fraction accuracy wins: top 1%: 3/3, top 2%: 3/3, top 5%: 3/3, top 10%: 3/3, top 20%: 3/3.

**HGB COMPACT versus HGB CORE**

| Metric | COMPACT HGB wins | Losing years | Mean delta | Validation-n-weighted delta |
|---|---:|---|---:|---:|
| accuracy | 2/3 | 2024 | +0.000088 | +0.000079 |
| balanced_accuracy | 2/3 | 2024 | +0.000292 | +0.000278 |
| log_loss | 3/3 | None | -0.000272 | -0.000274 |
| brier | 3/3 | None | -0.000127 | -0.000128 |
| roc_auc | 3/3 | None | +0.000656 | +0.000658 |
| pr_auc | 3/3 | None | +0.000768 | +0.000768 |
| ece | 1/3 | 2022, 2024 | +0.000259 | +0.000258 |

Mean/weighted deltas: **DESCRIPTIVE WALK-FORWARD AGGREGATE**; not a final holdout estimate.
Matched top-fraction accuracy wins: top 1%: 2/3, top 2%: 2/3, top 5%: 1/3, top 10%: 3/3, top 20%: 0/3.

**HGB COMPACT calibration drift**

| Year | Train positive rate | Validation positive rate | Mean prediction | Prediction minus observed | ECE | Max bin gap (n >= 100) |
|---|---:|---:|---:|---:|---:|---:|
| 2022 | 0.525839 | 0.537799 | 0.533815 | -0.003983 | 0.004052 | 0.019181 |
| 2023 | 0.530762 | 0.542322 | 0.539710 | -0.002612 | 0.005124 | 0.035586 |
| 2024 | 0.534277 | 0.543808 | 0.544013 | 0.000204 | 0.007728 | 0.044845 |

**HGB COMPACT confidence across every year**

| Selection | Year | n | Coverage | Accuracy | Wilson 95% | Mean confidence | Positive prediction share | Tiny n |
|---|---|---:|---:|---:|---|---:|---:|---|
| >=0.65 | 2022 | 30,873 | 20.27% | 70.72% | 70.21%–71.23% | 69.89% | 81.48% | False |
| >=0.65 | 2023 | 34,581 | 21.39% | 70.99% | 70.51%–71.46% | 70.35% | 83.59% | False |
| >=0.65 | 2024 | 38,717 | 23.14% | 71.74% | 71.29%–72.18% | 70.45% | 83.34% | False |
| >=0.70 | 2022 | 11,642 | 7.64% | 75.48% | 74.69%–76.25% | 74.37% | 97.20% | False |
| >=0.70 | 2023 | 14,538 | 8.99% | 75.71% | 75.01%–76.40% | 74.71% | 97.28% | False |
| >=0.70 | 2024 | 16,562 | 9.90% | 76.92% | 76.28%–77.56% | 74.78% | 96.40% | False |
| >=0.75 | 2022 | 3,869 | 2.54% | 80.12% | 78.84%–81.35% | 78.97% | 99.97% | False |
| >=0.75 | 2023 | 5,454 | 3.37% | 80.11% | 79.03%–81.14% | 78.96% | 100.00% | False |
| >=0.75 | 2024 | 6,320 | 3.78% | 81.90% | 80.93%–82.83% | 78.96% | 99.98% | False |
| >=0.80 | 2022 | 1,188 | 0.78% | 85.27% | 83.14%–87.17% | 83.29% | 100.00% | False |
| >=0.80 | 2023 | 1,628 | 1.01% | 85.38% | 83.58%–87.01% | 83.30% | 100.00% | False |
| >=0.80 | 2024 | 1,919 | 1.15% | 87.55% | 85.99%–88.95% | 83.17% | 100.00% | False |
| top 5% | 2022 | 7,616 | 5.00% | 77.43% | 76.48%–78.35% | 76.21% | 99.38% | False |
| top 5% | 2023 | 8,083 | 5.00% | 78.34% | 77.43%–79.22% | 77.34% | 99.88% | False |
| top 5% | 2024 | 8,367 | 5.00% | 80.59% | 79.73%–81.42% | 77.82% | 99.75% | False |
| top 10% | 2022 | 15,231 | 10.00% | 74.55% | 73.85%–75.23% | 73.18% | 94.20% | False |
| top 10% | 2023 | 16,166 | 10.00% | 75.19% | 74.52%–75.85% | 74.21% | 96.28% | False |
| top 10% | 2024 | 16,734 | 10.00% | 76.91% | 76.26%–77.54% | 74.73% | 96.29% | False |

Fixed-rule instability/absence/overconfidence flags: None.
Small samples and predicted-direction concentration remain visible; no threshold is selected.

**Paired hard predictions: Logistic COMPACT versus HGB COMPACT**

| Year | Same | Changed | Changed share | Both correct | Both wrong | Logistic only correct | HGB only correct |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2022 | 139057 | 13249 | 8.70% | 84641 | 54416 | 6650 | 6599 |
| 2023 | 149462 | 12191 | 7.54% | 91300 | 58162 | 5981 | 6210 |
| 2024 | 155926 | 11405 | 6.82% | 95564 | 60362 | 5508 | 5897 |

2024 reproduces committed ML-007B within 1e-10 for every comparison metric and all four models.

### Interpretation and next research step

Both markets improve all five probability-quality metrics against Logistic
COMPACT in 3/3 years and improve accuracy at every prescribed top fraction in
3/3 years. Proper scores also beat the prior every year. This supports the
research challenger verdict without relying on accuracy: OVER_2_5 accuracy and
balanced accuracy actually decline in 2022 versus Logistic.

BTTS remains a modest discriminator (HGB COMPACT ROC-AUC .571–.583), with
stable top-5% accuracy of 65.19%, 66.19%, 67.22%. ECE is .005814, .004621,
.003865. COMPACT loses log loss/Brier to CORE in 2022 and 2023 and has worse ECE
in all three years. The tiny aggregate proper-score difference and mixed AUC/
ranking evidence do not establish COMPACT as necessary, nor a decisive all-year
CORE winner under the predeclared profile rule.

BTTS >=.75 selections are entirely negative predictions; n is only 156/93/108.
At >=.80 n is 54/17/32 and accuracy spans 10.78 percentage points. The more
extreme ladder reinforces this limitation: >=.85 n is 12/3/5 (accuracy
100%/66.67%/100%); >=.90 n is 1/0/0, absent in 2023 and 2024. These counts
cannot support a production threshold or a broad high-confidence claim.

OVER_2_5 has stronger discrimination (.633–.643), top-5% accuracy of
77.43%, 78.34%, 80.59%, and ECE .004052, .005124, .007728. COMPACT improves
CORE log loss/Brier/AUC in every year, but gains are small (mean log-loss delta
-.000272), ECE worsens in two years (mean delta +.000259), and top-5% ranking
wins only once. Its overall profile verdict remains inconclusive rather than a
claim that the compact features are necessary.

OVER_2_5 >=.80 has n 1,188/1,628/1,919 and accuracy 85.27%/85.38%/87.55%; all
predictions are positive. Even here the extreme >=.90 tail is small: n 26/40/43.
The selected OVER probabilities tend to be conservative, not systematically
overconfident by the predeclared rule. Neither market shows systematic
supported overconfidence across the six reported cross-year selections. Small
bins and direction-specific behavior are still limitations; low global ECE is
not a guarantee of calibration in every subgroup.

**Next safe step: BV-001 — bookmaker odds and value-readiness audit**, for
both markets, with strictly point-in-time bookmaker timestamps and availability.
Retain both HGB CORE and COMPACT as research references because profile selection
is unresolved. No bookmaker data were accessed here, no ROI or EV was calculated,
and no production model or threshold is frozen. The 2025 holdout remains sealed.

### Execution evidence

Data loading/preparation: 54.8s. Total runtime: 932.4s. Peak process RSS: 4691.0 MiB.
Per-model/fold fit and prediction timings are recorded in the JSON. Training used one thread.
Real-artifact fold, calibration, confidence, paired-count, safety and reproduction invariants passed.
75 safe tests passed via `.venv/bin/python -m scripts.run_ml007c --test`.
Database requests: 0. External API requests: 0. Migrations: None. 2025 UNTOUCHED.
