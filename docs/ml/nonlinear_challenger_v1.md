# ML-005A — First Nonlinear 1X2 Challenger

Status: **PROVISIONAL_RESEARCH_RESULT**. 2025 final holdout remains locked.

## Fixed experiment

HistGradientBoostingClassifier is the first nonlinear challenger because it is
already installed with sklearn, supports nonlinear numeric interactions and
handles NaN natively. No CatBoost, XGBoost, LightGBM or other dependency was added.
The installed sklearn **1.9.0** signature and bundled estimator documentation
were inspected before implementation; every requested parameter is supported.
No library substitution or architectural change was necessary.

Exactly four models are fitted, once each:

| Model | Input | Features | Preprocessing |
|---|---|---:|---|
| logistic_core | Existing CORE | 130 | TRAIN median imputer + TRAIN StandardScaler |
| logistic_compact | CORE + ML-004C summaries | 148 | Same Logistic pipeline |
| hgb_core | Existing CORE | 130 | Native NaN; no scaling/imputation |
| hgb_compact | CORE + ML-004C summaries | 148 | Native NaN; no scaling/imputation |

The Logistic estimator and parameters are imported unchanged from ML-003B.
COMPACT calls the original ML-004C `compact_features`, `compact_definitions` and
`coverage_structure` functions. Only the stable identifier
`core_compact_coverage_v1` was added to ML-004C; none of its formulas, 192 source
counts, ordering or 18 output feature definitions changed. Known nontrivial
fixtures and the full Logistic reference regression protect these semantics.

The single HGB configuration is fixed before evaluation:

```python
HistGradientBoostingClassifier(
    loss="log_loss",
    learning_rate=0.05,
    max_iter=200,
    max_leaf_nodes=31,
    min_samples_leaf=100,
    l2_regularization=1.0,
    early_stopping=False,
    random_state=0,
    categorical_features=None,
    class_weight=None,
)
```

Other installed estimator defaults are recorded in each model's full
`parameters` field (including max_bins=255, max_depth=None, max_features=1.0).
Categorical handling is explicitly disabled because all inputs are numeric.
`early_stopping=False` prevents the implicit random TRAIN holdout; the code
checks `do_early_stopping_` is false and all 200 iterations completed. The
inactive default `validation_fraction` in recorded parameters does not create
an internal split. No X_val/y_val is passed. Native binning/missing directions
are learned from TRAIN only. Fit and prediction run with one thread.

There is no hyperparameter search, class weighting, feature importance selection,
permutation importance, new calibration fit, model persistence or joblib output.
Definitions and parameters are never revised in response to validation metrics.

## Temporal and regression safeguards

The existing CSV is unchanged:

- TRAIN: [2020-01-01, 2024-01-01), 538,503 rows.
- VALIDATION: [2024-01-01, 2025-01-01), 169,809 rows.
- 2025: locked; not evaluated or read as feature/target data.

A timestamp-only preflight rejects unbounded or invalid dates before loading any
feature or target. The existing loader enforces chronological isolation, unique
match IDs, finite-or-missing numeric inputs and H/D/A labels. It loads only
130 CORE columns, 192 source counts, target_result, match_id and start_timestamp.
The raw count inputs are dropped after deriving COMPACT and availability masks.
Statistics measurements, xG, odds, injuries, provider inputs and metadata IDs
never enter a model matrix. No database or provider requests are performed.

Both Logistic references must reproduce the committed ML-004C report before
HGB starts. Guards compare feature lists, recipe definitions, Logistic parameters,
methodology version, chronological match-ID hashes and row counts. After each
Logistic fit, accuracy, balanced accuracy, log loss, Brier, ECE and mean/median
maximum probability must match within absolute tolerance 1e-10. Confusion
matrices, supports, prediction counts and fixed-0.75 selection counts/compositions
must match exactly. Selected accuracy, coverage and mean confidence also use
1e-10 tolerance. A mismatch stops the run and does not write a result report.

The management command deliberately has no option to bypass reference checks,
tune parameters, choose a threshold or open 2025. Its reference is the committed
`artifacts/ml/ml004c_coverage_signal_audit.json` file. Alternative datasets must
not silently be treated as reproductions of that experiment.

## Probability and class diagnostics

All estimator outputs are mapped from `classes_` into the shared H/D/A order,
then checked for finite entries, [0,1] bounds and row sums equal to one.
Primary metrics reuse existing helpers: accuracy, balanced accuracy, multiclass
log loss, summed three-class Brier, confusion matrix, true support, predicted
counts, mean/median maximum probability and ECE. Balanced accuracy is null for
a segment without all three actual classes, rather than implying a full
three-class result.

Per-class precision, recall, F1 and support are included for all models.
Undefined precision or recall is null; F1 is zero when actual/predicted support
exists but there are no true positives. Draw diagnostics include predicted D
count/share, precision/recall/F1, maximum P(D) over all rows, maximum P(D) among
rows actually predicted D, predicted-D confidence counts at 0.50/0.60/0.75,
and mean P(D) separately for actual draws and non-draws.

ECE uses the existing fixed maximum-confidence bins:
[0.30,0.40), [0.40,0.50), [0.50,0.60), [0.60,0.70), [0.70,0.80),
[0.80,0.90), [0.90,1.00]. Gap = accuracy − mean confidence. Full bin statistics
are reported for HGB COMPACT. There is no Platt, isotonic or temperature scaling.

Comparisons report candidate-minus-reference accuracy/balanced accuracy and
reference-minus-candidate log loss/Brier/ECE, so positive loss improvement means
the challenger is better. Both probability quality and hard predictions must be
considered; accuracy alone is not a promotion criterion.

## Confidence and ranking

The fixed diagnostic table uses exactly 0.40, 0.45, 0.50, 0.55, 0.60, 0.65,
0.70, 0.75, 0.80, 0.85 and 0.90. Its shared schema uses `predictions_count` for
n and `coverage_percent` for percentage coverage. `low_support` means n <200.
Other policy and matched-coverage fields express coverage as a fraction.
No threshold is selected from this table.

The inherited candidate policy remains **confidence >=0.75**, with n, coverage,
accuracy, nominal Wilson 95% CI, mean confidence and predicted/actual H/D/A.
**0.75 originated in Logistic development validation and is not automatically
valid as an HGB production threshold.** HGB at this threshold is descriptive.

**MATCHED COVERAGE DIAGNOSTIC** selects exactly the Logistic COMPACT fixed-0.75
count N (12,379 on the reference CSV) for each model. It ranks maximum probability
descending, then UTC kickoff ascending and numeric match ID ascending for ties.
N is not searched, and no new threshold policy is inferred. Reported fields are
n, coverage, accuracy, mean confidence, predicted/actual H/D/A and selected-ID
SHA256. This measures ranking quality despite different probability scales.

## Stability and paired diagnostics

HGB COMPACT retains every January–December validation month and all four
quarters, with global metrics and the full fixed-0.75 policy statistics.
HGB CORE and HGB COMPACT report all/mature/cold history segments using the exact
ML-003B rule: cold iff either team's prior-match count <5; mature is complement.
HGB COMPACT also reports stats-history available/unavailable using the ML-004B
criterion: any registered statistics count >0. No segment exclusions or
segment-specific parameter/threshold adjustments are made.

Logistic COMPACT vs HGB COMPACT churn reuses ML-004B selection diagnostics with
explicit Logistic/HGB labels: intersection, union, Logistic-only, HGB-only,
Jaccard, subgroup accuracies/confidences/actual H/D/A, and deterministic IDs.
Hard-prediction agreement includes same/different counts/shares and directed
H/D/A transitions. Paired correctness reuses the exact existing binomial helper
for HGB CORE vs Logistic CORE and HGB COMPACT vs Logistic COMPACT:
b = reference correct / challenger wrong, c = reference wrong / challenger
correct. Both-correct and both-wrong counts are also reported. These are research
diagnostics, not independent-match evidence of production superiority.

Identity hashes follow the previous convention: newline-separated match IDs,
no trailing newline, ordered by UTC kickoff then numeric match ID. Matched
coverage uses confidence order for selection and chronological order for hashing.

## Runtime and execution

Per-model runtime reports feature count, fit seconds, prediction/evaluation
seconds (prediction plus primary metrics/reference verification). Shared
diagnostics, CSV load, compact preparation and total time are separate.
Peak RSS is cumulative process lifetime high-water mark, not isolated HGB memory.
The JSON report is the only output artifact; no estimator is persisted.

```bash
.venv/bin/python -u manage.py evaluate_nonlinear_challenger_1x2 --settings=config.settings_test --dataset datasets/ml003b_core_train2020_2023_validation2024.csv --output artifacts/ml/ml005a_nonlinear_challenger_validation.json
```

The command refuses to overwrite existing JSON. A repeat run must use a new
output path. Test settings avoid production database configuration and command
system/migration checks are disabled; no ORM query is issued.

Safe tests use synthetic fixtures, `SimpleTestCase` database prohibition,
socket/DNS blockers and model-persistence blockers:

```bash
.venv/bin/python manage.py test tests.safe.test_nonlinear_challenger tests.safe.test_coverage_signal_audit tests.safe.test_stats_value_decomposition tests.safe.test_core_vs_stats tests.safe.test_global_1x2_baseline tests.safe.test_high_confidence_policy_audit tests.safe.test_feature_registry --settings=config.settings_test --verbosity=1
```

## Executed result on the requested CSV

All **62 safe tests passed** across ML-005A and the relevant ML-003/004 suites.
The four-model full CSV run completed with 538,503 TRAIN and 169,809 VALIDATION
rows, identical recorded match-ID hashes for every model, and zero ignored rows.
Both Logistic references passed the 1e-10 guards. All 200 HGB iterations ran.
No feature definitions or model parameters were changed after evaluation.

### Primary probability and classification metrics

| Model | Features | Accuracy | Balanced acc. | Log loss | Brier | ECE |
|---|---:|---:|---:|---:|---:|---:|
| logistic_core | 130 | 0.517146 | 0.435699 | 0.991854 | 0.591740 | 0.017124 |
| logistic_compact | 148 | 0.519607 | 0.437235 | 0.988424 | 0.589263 | 0.014421 |
| hgb_core | 130 | 0.519036 | 0.435866 | 0.988361 | 0.589560 | 0.005643 |
| hgb_compact | 148 | 0.521928 | 0.438165 | 0.985259 | 0.587336 | 0.003983 |

| Comparison | Accuracy delta | Balanced acc. delta | Log loss improvement | Brier improvement | ECE improvement |
|---|---:|---:|---:|---:|---:|
| hgb_compact_vs_hgb_core | 0.002891 | 0.002300 | 0.003102 | 0.002224 | 0.001660 |
| hgb_compact_vs_logistic_compact | 0.002320 | 0.000931 | 0.003165 | 0.001928 | 0.010439 |
| hgb_core_vs_logistic_core | 0.001890 | 0.000167 | 0.003493 | 0.002180 | 0.011482 |

### Inherited fixed >=0.75 diagnostic

| Model | n | Coverage % | Accuracy | Wilson 95% | Mean confidence | Predicted H/D/A |
|---|---:|---:|---:|---|---:|---|
| logistic_core | 12,401 | 7.303 | 0.801710 | [0.794599, 0.808633] | 0.822333 | 9223/0/3178 |
| logistic_compact | 12,379 | 7.290 | 0.805962 | [0.798901, 0.812833] | 0.824238 | 9243/0/3136 |
| hgb_core | 11,202 | 6.597 | 0.822353 | [0.815165, 0.829320] | 0.817275 | 8094/0/3108 |
| hgb_compact | 11,374 | 6.698 | 0.822929 | [0.815806, 0.829835] | 0.816818 | 8315/0/3059 |

### MATCHED COVERAGE DIAGNOSTIC

Exactly N=12,379 for each model (7.289955% of validation). This is not a
threshold policy and N was not searched.

| Model | n | Accuracy | Mean confidence | Predicted H/D/A |
|---|---:|---:|---:|---|
| logistic_core | 12,379 | 0.801599 | 0.822462 | 9207/0/3172 |
| logistic_compact | 12,379 | 0.805962 | 0.824238 | 9243/0/3136 |
| hgb_core | 12,379 | 0.812990 | 0.810417 | 8934/0/3445 |
| hgb_compact | 12,379 | 0.816786 | 0.811060 | 9053/0/3326 |

### Draw discrimination

| Model | Predicted D | D share % | Precision D | Recall D | F1 D | Max P(D) | Mean P(D), actual D | Mean P(D), non-D |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| logistic_core | 174 | 0.102 | 0.367816 | 0.001621 | 0.003227 | 0.381211 | 0.242235 | 0.225011 |
| logistic_compact | 198 | 0.117 | 0.353535 | 0.001773 | 0.003528 | 0.377060 | 0.242694 | 0.225102 |
| hgb_core | 753 | 0.443 | 0.335989 | 0.006407 | 0.012574 | 0.426508 | 0.243109 | 0.225451 |
| hgb_compact | 814 | 0.479 | 0.331695 | 0.006838 | 0.013399 | 0.456641 | 0.244123 | 0.226003 |

| Model | Predicted D, confidence >=0.50 | >=0.60 | >=0.75 |
|---|---:|---:|---:|
| logistic_core | 0 | 0 | 0 |
| logistic_compact | 0 | 0 | 0 |
| hgb_core | 0 | 0 | 0 |
| hgb_compact | 0 | 0 | 0 |

### Monthly and quarterly HGB COMPACT

| Period | Global accuracy | Log loss | >=0.75 n | Coverage % | Accuracy | Wilson 95% | Mean confidence |
|---|---:|---:|---:|---:|---:|---|---:|
| 2024-01 | 0.524950 | 0.985352 | 661 | 6.915 | 0.815431 | [0.784063, 0.843154] | 0.812802 |
| 2024-02 | 0.502798 | 1.003142 | 808 | 6.111 | 0.792079 | [0.762747, 0.818647] | 0.812537 |
| 2024-03 | 0.518177 | 0.994278 | 1,114 | 6.044 | 0.808797 | [0.784659, 0.830813] | 0.814195 |
| 2024-04 | 0.528796 | 0.978350 | 1,214 | 6.385 | 0.845964 | [0.824569, 0.865176] | 0.815350 |
| 2024-05 | 0.531436 | 0.971989 | 1,085 | 6.741 | 0.841475 | [0.818543, 0.861997] | 0.817560 |
| 2024-06 | 0.563033 | 0.941079 | 954 | 10.047 | 0.854298 | [0.830489, 0.875265] | 0.824192 |
| 2024-07 | 0.537648 | 0.971760 | 765 | 8.889 | 0.807843 | [0.778413, 0.834197] | 0.816914 |
| 2024-08 | 0.514924 | 0.992137 | 1,066 | 6.770 | 0.817073 | [0.792740, 0.839129] | 0.815025 |
| 2024-09 | 0.508883 | 0.995372 | 1,052 | 5.990 | 0.824144 | [0.799972, 0.845958] | 0.820529 |
| 2024-10 | 0.516707 | 0.992854 | 1,078 | 6.189 | 0.803340 | [0.778553, 0.825972] | 0.817292 |
| 2024-11 | 0.520877 | 0.984698 | 991 | 6.445 | 0.829465 | [0.804787, 0.851599] | 0.821577 |
| 2024-12 | 0.514430 | 0.992527 | 586 | 6.311 | 0.820819 | [0.787710, 0.849749] | 0.809445 |
| 2024-Q1 | 0.514814 | 0.995051 | 2,583 | 6.268 | 0.805265 | [0.789545, 0.820079] | 0.813320 |
| 2024-Q2 | 0.537037 | 0.968121 | 3,253 | 7.293 | 0.846911 | [0.834128, 0.858874] | 0.818680 |
| 2024-Q3 | 0.517059 | 0.989308 | 2,883 | 6.878 | 0.817204 | [0.802677, 0.830887] | 0.817534 |
| 2024-Q4 | 0.517728 | 0.989802 | 2,655 | 6.309 | 0.816949 | [0.801785, 0.831197] | 0.817160 |

### History and coverage segments

| Model / segment | Rows | Accuracy | Log loss | Brier | ECE | >=0.75 n | Selected accuracy |
|---|---:|---:|---:|---:|---:|---:|---:|
| hgb_compact / all | 169,809 | 0.521928 | 0.985259 | 0.587336 | 0.003983 | 11,374 | 0.822929 |
| hgb_compact / cold_limited_history | 9,099 | 0.570612 | 0.935134 | 0.553595 | 0.013705 | 1,097 | 0.817685 |
| hgb_compact / mature_history | 160,710 | 0.519171 | 0.988097 | 0.589246 | 0.004456 | 10,277 | 0.823489 |
| hgb_core / all | 169,809 | 0.519036 | 0.988361 | 0.589560 | 0.005643 | 11,202 | 0.822353 |
| hgb_core / cold_limited_history | 9,099 | 0.567755 | 0.937209 | 0.555045 | 0.012655 | 1,181 | 0.815411 |
| hgb_core / mature_history | 160,710 | 0.516278 | 0.991257 | 0.591514 | 0.005780 | 10,021 | 0.823171 |
| hgb_compact / stats_history_available | 50,249 | 0.521642 | 0.983498 | 0.585916 | 0.008813 | 3,912 | 0.826943 |
| hgb_compact / stats_history_unavailable | 119,560 | 0.522048 | 0.985999 | 0.587932 | 0.003787 | 7,462 | 0.820826 |

The JSON includes full confusion matrices and per-class precision/recall/F1,
all eleven fixed confidence thresholds, calibration bins, segment Wilson
intervals/composition/confidence, churn subgroup identities and paired counts.

### Compute cost

| Model | Features | Fit seconds | Prediction/evaluation seconds |
|---|---:|---:|---:|
| logistic_core | 130 | 48.38 | 1.23 |
| logistic_compact | 148 | 54.92 | 1.26 |
| hgb_core | 130 | 204.98 | 5.62 |
| hgb_compact | 148 | 234.68 | 5.86 |

CSV load: 147.21 s; compact preparation: 4.30 s; shared diagnostics: 9.61 s; total: 718.46 s; process peak RSS: 7563.18 MiB.

## Interpretation and limitations

The fixed nonlinear challenger adds a **modest global classification gain with
better probability quality and high-confidence ranking**. Relative to Logistic
COMPACT, HGB COMPACT gains 0.23203 percentage points in accuracy, improves log
loss by 0.003165 and Brier by 0.001928, and reduces ECE from 0.014421 to 0.003983.
There is no accuracy-versus-probability-quality deterioration in the requested
aggregate comparisons. HGB CORE also improves probability metrics over Logistic
CORE, but its balanced-accuracy gain is only 0.000167. Compact coverage still
adds signal under HGB: accuracy +0.28915 percentage points and log loss
improvement 0.003102 relative to HGB CORE.

At inherited >=0.75, HGB COMPACT accuracy is 0.822929 versus 0.805962 for
Logistic COMPACT, but it selects 1,005 fewer rows. The matched-coverage comparison
retains a 1.08248 percentage-point gain at exactly 12,379 rows: 0.816786 versus
0.805962, or 134 more correct predictions on each model's own selected population.
This supports improved ranking as well as a different probability scale. It does
not justify automatic deployment of the Logistic 0.75 policy on HGB.

**Draw recognition is not solved.** HGB COMPACT predicts 814 draws versus 198,
with 270 true-positive draws out of 39,488 actual draws. Recall rises from
0.1773% to 0.6838%, F1 from 0.003528 to 0.013399, but precision falls from
35.35% to 33.17%. It predicts D on only 0.479% of rows despite 23.254% actual
D support. Maximum P(D) is 0.456641, so there are no D predictions at confidence
0.50, 0.60 or 0.75. Mean P(D) separation between actual draws and non-draws is
0.018119 versus 0.017593 for Logistic COMPACT, a very small absolute increase.
The model's probability/ranking improvements should not be described as a
material resolution of draw discrimination.

HGB COMPACT global accuracy and fixed-policy accuracy improve over Logistic
COMPACT in all four quarters. Monthly fixed-policy accuracy ranges from 0.792079
(February) to 0.854298 (June); global accuracy improves in 11 of 12 months, with a December decline of
0.11846 percentage points versus Logistic COMPACT. Monthly log loss improves
in all 12 months. Low aggregate
ECE does not imply perfect calibration in every bin: the 0.90–1.00 bin has
822 rows and an accuracy-minus-confidence gap of +0.032090. It also does not
measure class-specific draw calibration.

The fixed-policy intersection contains 9,555 rows, the union 14,198, Logistic-only
2,824 and HGB-only 1,819 (Jaccard 0.672982). Logistic-only rows have Logistic
accuracy 0.711402; HGB-only rows have HGB accuracy 0.765256. Both models score
0.833909 in the intersection. Much of the fixed-policy gain therefore reflects
confidence-based selection movement, consistent with matched-coverage gains;
it should not be confused with a 1.70 percentage-point gain in all-row accuracy.

On all validation rows, Logistic COMPACT and HGB COMPACT agree on 159,317
predictions (93.8213%) and differ on 10,492. Paired counts are b=3,687, c=4,081,
net +394 correct predictions, with nominal exact binomial p=8.20e-6. For HGB CORE
vs Logistic CORE, b=4,345 and c=4,666 (net +321; p=0.000748). Match dependence
and repeated development work on 2024 limit any inferential interpretation.

HGB COMPACT fit took 234.68 seconds versus 54.92 for Logistic COMPACT, with
prediction/evaluation 5.86 versus 1.26 seconds. The comparison includes native
missing handling versus median imputation as well as nonlinear model structure;
it does not causally isolate interactions from missingness treatment.

No API compatibility or reference-regression blocker was found. The safe suite
emits the previously documented non-fatal pandas fragmentation warning while
constructing ML-004C fixture references; ML-005A itself avoids those metadata
insertions. No collectors, normalization, schema, targets, registry membership,
Logistic methodology or compact formulas were changed.

The next safe step is review of this frozen provisional challenger, especially
its draw weakness, probability calibration and compute cost. No production model
or policy was selected, no additional parameter configurations were tested, and
2025 remains locked.
