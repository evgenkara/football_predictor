# BV-002B-EXP1R1 — corrected controlled historical baselines

Protocol frozen September 13, 2026, before GB_V2 fitting or corrected validation
evaluation. Results are appended only after the frozen run.

## Correction and preserved history

`FOOTBALL_GB_V1` remains `CONTRACT_INVALIDATED` for model selection. Its historical
validation metrics remain unchanged evidence of the object actually fitted, but
the implicit `early_stopping="auto"` randomized 10% TRAIN split conflicted with
EXP1's no-random-split contract. This was reproducible and caused no cross-split
leakage.

The corrected model is explicitly new: `FOOTBALL_GB_V2`. It changes only the
early-stopping contract by setting `early_stopping=False` and
`validation_fraction=None`. It retains `HistGradientBoostingClassifier`, log-loss
objective, learning rate 0.05, `max_iter=100`, 15 leaf nodes, minimum leaf size 30,
L2 regularization 1.0, and seed 20260913. All 100 iterations must execute, no
internal validation split or validation-score sequence may exist, and all 45,861
TRAIN rows must enter preprocessing and fitting.

## Unchanged experiment protocol

The immutable HIST2 input, 45,861/12,118 TRAIN/VALIDATION split, fixed
HOME/DRAW/AWAY order, TRAIN-median imputation with missingness indicators, closing
consensus, metric implementations, clipping epsilon, and 50-feature football-only
schema are unchanged from EXP1. The schema hash must remain
`4681dd504f2e07da3035b1f263478f40413d3c2b5a2e3d2eb00ef77e3b08d678`.

The comparison is exactly global TRAIN class frequency, historical closing market,
unchanged `FOOTBALL_LOGISTIC_V1`, and corrected `FOOTBALL_GB_V2`. No Poisson,
market augmentation, new feature, calibration fit, tuning, or threshold is allowed.
Primary metrics are multiclass log loss and summed-class Brier; accuracy, macro ECE,
class precision/recall, and confusion matrices are secondary.

GB_V2 is selected as the single next-stage football candidate only if its validation
log loss and Brier are both no worse than logistic and all contract, leakage, and
reproducibility checks pass. Otherwise logistic is selected. Accuracy does not
control selection.

The run fits GB_V2 twice from identical inputs and requires byte-identical float64
prediction arrays, identical metrics, and an identical estimator specification
hash. EXP1 artifacts are not overwritten; corrected artifacts use
`research/output/exp1r1/`.

HISTORICAL_TEST remains sealed at the EXP1 pre-parse boundary. Its previously
outcome-blind identity hash
`245282aac61e2331a04b51b59b304a3b7b841664a23fa72b5c5dffeaa9f8e9eb`
is retained without regeneration. BV-002B2 is inaccessible.

## Results

The corrected run completed with 45,861 TRAIN and 12,118 VALIDATION rows.

| Candidate | Log loss | Summed-class Brier | Accuracy | Macro ECE |
|---|---:|---:|---:|---:|
| HISTORICAL CLOSING MARKET BASELINE | 1.003379 | 0.600414 | 49.99% | 0.01075 |
| FOOTBALL_GB_V2 | 1.032941 | 0.620390 | 47.33% | 0.01033 |
| FOOTBALL_LOGISTIC_V1 | 1.035678 | 0.622484 | 47.34% | 0.00945 |
| GLOBAL_CLASS_FREQUENCY | 1.076142 | 0.651112 | 43.45% | 0.00345 |

Log-loss and Brier rankings are closing market, GB_V2, logistic, then global prior.
Accuracy ranks closing market, logistic, GB_V2, then global prior; logistic exceeds
GB_V2 accuracy by only 0.008 percentage points. GB_V2 beats logistic by 0.002737
log loss and 0.002094 Brier, satisfying the frozen primary-metric selection rule.

Relative to contract-invalid GB_V1 historical evidence, GB_V2 has 0.001211 higher
log loss, 0.000813 higher Brier, and 0.330 percentage points lower accuracy. This
small diagnostic difference does not control selection.

GB_V2 macro ECE is 0.01033 versus logistic 0.00945 and closing market 0.01075.
Its class ECE is 0.00824 HOME, 0.01328 DRAW, and 0.00946 AWAY. GB_V2 precision /
recall is 48.15% / 84.29% HOME, 31.34% / 0.64% DRAW, and 45.06% / 35.82% AWAY.
The familiar low DRAW argmax rate remains descriptive and was not threshold-tuned.

The fitted contract reconciles exactly: TRAIN imputer rows 45,861; validation fit
rows zero; `early_stopping=False`; `validation_fraction=None`; effective early
stopping false; 100 of 100 iterations executed; and zero internal validation-score
entries. The model configuration hash is
`a057a37704cf87bd1ed957bce941ec39a6e62ff9744fe93e0a9a2d35d51284c0`.

Both the in-run two-fit replay and a separate full command replay produced identical
metrics, prediction arrays, configuration hash, and byte-identical validation
prediction artifact. No leakage was detected. HISTORICAL_TEST remained sealed with
zero labels loaded and zero metrics computed; BV-002B2 was not accessed.

Verification passed: 17 targeted EXP1R1 tests and 304 broader safe tests using
isolated in-memory SQLite with requests and urllib HTTP blocked. Migration drift
reported no changes.

The single selected next-stage football candidate is `FOOTBALL_GB_V2`.

**BV-002B-EXP1R1 CORRECTED BASELINE READY.** The exact next task is
`BV-002B-EXP2R1 — run frozen validation diagnostics for FOOTBALL_GB_V2 and freeze
the one-time historical-test evaluation protocol`, retaining logistic V1 as the
simplicity reference and keeping both HISTORICAL_TEST and BV-002B2 sealed.
