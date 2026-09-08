# ML-007B — binary probabilistic development baselines

Run from the repository root, using the existing environment:

```bash
.venv/bin/python -m scripts.run_ml007b --test
.venv/bin/python -m scripts.run_ml007b
```

The output is `artifacts/ml/ml007b_multi_market_baselines.json`. Existing output
files are refused; use `--output` for an explicitly requested reproduction. The
runner blocks network, database connections and dotenv loading. It initializes
only the `football` model declarations with Django's dummy database backend,
because the existing feature registry imports the canonical dataset module.
Neither project settings nor production startup hooks are loaded.

## Fixed protocol

The two explicitly supplied development CSVs are checked against ML-007A4 audit
SHA256 values before modeling. Both must contain exactly 708,312 rows, without
any duplicate or noncanonical match IDs. Ordered canonical IDs, UTC kickoffs and
provider fixture IDs must agree. Ordered ID hashes are SHA256 of each canonical
decimal match ID followed by LF. Dates outside `[2020-01-01, 2025-01-01)` are
rejected in an identity-only preflight before feature materialization.

Only `market_target_eligible=1` rows enter either split. Every unavailable row
must retain explicit reasons and blank labels. Labels come exclusively from
`global_api_football_market_targets_v1`; no score is interpreted or reconstructed.
The sidecar reader projects identity, eligibility/reasons and the two required
labels; it does not materialize scores or raw provenance fields.

Train is `[2020-01-01, 2024-01-01)` and validation is
`[2024-01-01, 2025-01-01)`. Within each split rows sort by UTC kickoff and numeric
match ID. There is no random split, validation fitting, tuning or walk-forward.

Each market gets the same five models: train-positive-rate prior, logistic CORE,
logistic COMPACT, HGB CORE and HGB COMPACT. The existing 130-feature `core_v1`
registry and exact 18-summary ML-004C coverage recipe are reused. Only explicit
profile columns enter estimators. Other targets and sidecar metadata never enter
the feature matrix. The logistic pipeline uses train median imputation, train
standard scaling, and the existing fixed lbfgs configuration (C=1, max_iter=5000,
tol=1e-4, random_state=0). Nonconvergence fails the run without tuning. HGB uses
the exact ML-005A parameters, native NaN support and 200 iterations without early
stopping. Fitting and prediction use one thread. No estimators are persisted.

## Probability diagnostics

Brier is the binary mean squared probability error, range `[0,1]`. PR-AUC is
non-interpolated average precision. ECE is positive-probability calibration,
computed as the count-weighted absolute gap between bin mean probability and
observed positive rate. Ten bins use `[lower, upper)`; the last includes 1.
Empty-bin quantities are null, with zero contribution to ECE.

Hard prediction is `p >= 0.5`; confidence is `max(p, 1-p)`. All eight requested
confidence thresholds are descriptive and remain reported, including empty
selections. Wilson 95% intervals use z=1.959963984540054. They do not adjust for
match dependence. Directional precision measures correctness within each
predicted direction. Ranking uses the fixed top 1%, 2%, 5%, 10%, 20%, rounding
selected n upward, with kickoff and match ID resolving confidence ties.
Comparisons at these fractions have exactly matched coverage, independently
ranked for each model. Metric deltas are second model minus first; negative
loss/Brier/ECE deltas and positive accuracy/AUC deltas favor the second model.
Binary changed hard predictions cannot both be wrong; paired counts verify this.

The JSON serialization sorts keys, rejects NaN and omits variable timestamps and
runtime timings. It records input hashes, audit hash, registry, full profiles,
compact definitions/hash, parameters, package versions, random state and the
repository HEAD at execution (the implementation was uncommitted at that point).
The final implementation commit is recorded by Git, avoiding a self-referential
commit hash inside its own artifact.

2025 remains sealed. Frozen 1X2 V1, its manifest and threshold are unchanged.
There are no bookmaker odds, EV, betting strategies, calibration fitting or
production decisions. BTTS and OVER_2_5 are correlated; their probabilities must
not be combined under an independence assumption.

## Development findings

The population is 708,312 rows on both sides; the eligible split is 531,670 train and 167,331 validation rows. Excluded rows: 9,311. Unavailable reason counts are marginal and overlap; they are not summed to obtain excluded rows.

### BTTS

| Model | Accuracy | Log loss | Brier | ROC-AUC | ECE |
|---|---:|---:|---:|---:|---:|
| prior | 0.512398 | 0.692875 | 0.249864 | 0.500000 | 0.004195 |
| logistic_core | 0.555390 | 0.684295 | 0.245582 | 0.576687 | 0.007050 |
| logistic_compact | 0.555581 | 0.684287 | 0.245576 | 0.576761 | 0.007107 |
| hgb_core | 0.559358 | 0.682148 | 0.244562 | 0.582704 | 0.003714 |
| hgb_compact | 0.559585 | 0.682025 | 0.244501 | 0.583193 | 0.003865 |

HGB COMPACT is a **DEVELOPMENT_CHALLENGER**: it has the lowest log loss and Brier, highest ROC-AUC, lower ECE than logistic COMPACT, and higher accuracy at every prescribed top fraction than logistic COMPACT. No model or threshold is frozen.

Hard-prediction changes versus logistic COMPACT: 23,064 (13.7835%). Among changed rows, HGB alone is correct on 11,867, logistic alone on 11,197; both wrong: 0. These are paired descriptive counts, not independent-match significance claims.

### OVER_2_5

| Model | Accuracy | Log loss | Brier | ROC-AUC | ECE |
|---|---:|---:|---:|---:|---:|
| prior | 0.543808 | 0.689487 | 0.248172 | 0.500000 | 0.009531 |
| logistic_core | 0.604628 | 0.659229 | 0.233524 | 0.639757 | 0.010916 |
| logistic_compact | 0.604024 | 0.659170 | 0.233495 | 0.639921 | 0.010119 |
| hgb_core | 0.606588 | 0.657437 | 0.232782 | 0.642367 | 0.006951 |
| hgb_compact | 0.606349 | 0.657149 | 0.232648 | 0.643044 | 0.007728 |

HGB COMPACT is a **DEVELOPMENT_CHALLENGER**: it has the lowest log loss and Brier, highest ROC-AUC, lower ECE than logistic COMPACT, and higher accuracy at every prescribed top fraction than logistic COMPACT. No model or threshold is frozen.

Hard-prediction changes versus logistic COMPACT: 11,405 (6.8158%). Among changed rows, HGB alone is correct on 5,897, logistic alone on 5,508; both wrong: 0. These are paired descriptive counts, not independent-match significance claims.

### Calibration and coverage tradeoffs

COMPACT adds small proper-score and AUC improvements over CORE for both model families. For HGB, ECE is slightly worse with COMPACT for both targets, and OVER_2_5 accuracy is also slightly lower. BTTS ranking comparisons between HGB CORE and COMPACT are mixed. The compact coverage signal therefore adds modest, mixed value; robustness remains unproven.

For HGB COMPACT at the illustrative fixed confidence >=0.70: BTTS has n=417, coverage=0.2492%, accuracy=75.5396%, Wilson 95% CI=[71.1930%,79.4199%]; OVER_2_5 has n=16,562, coverage=9.8977%, accuracy=76.9231%, CI=[76.2752%,77.5585%]. This is one reported diagnostic, not a selected threshold.

BTTS confidence >=0.75 has only 108 predictions, all negative. OVER_2_5 confidence >=0.75 has 6,320 predictions, almost entirely positive. Strong tail accuracy cannot be generalized to the opposite direction or to substantial coverage. The full JSON includes every fixed threshold, directional precision, calibration bin and ranking fraction for all models, including prior.

At matched top 1% coverage (1,674 rows), HGB COMPACT accuracy is 71.8638% for BTTS versus logistic COMPACT 62.4851%, and 87.7539% for OVER_2_5 versus 85.1852%. These are ranking diagnostics only.

Next safe research step: **ML-007C — walk-forward robustness for BTTS and OVER_2_5**, using development years only. Carry HGB CORE as the compact ablation reference. Do not open 2025.
