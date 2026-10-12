# BV-002B-EXP1 — controlled historical baseline experiment

Protocol frozen September 13, 2026, before any EXP1 model fitting or validation
evaluation. Results are appended only after the frozen command completes; the
choices below are not revised in response to validation performance.

## Purpose and target

EXP1 estimates the difficulty of historical multiclass 1X2 prediction and creates
truthful reference points. The fixed class order is `HOME`, `DRAW`, `AWAY`.
This is not a final Magicscore model, a profitability experiment, or a betting
strategy. ROI and betting thresholds are out of scope.

The immutable input is HIST2 `UNIVERSE_A`, matrix SHA-256
`e1f5e0195c33a349e0c1240edae7781bd3f82db1cd96076b9c9fc74a1bbe9ff4`.
TRAIN is 45,861 matches before July 1, 2021. VALIDATION is 12,118 matches from
July 1, 2021 through June 30, 2023. HISTORICAL_TEST is sealed. EXP1 stops reading
the gzip stream at its first test marker, before parsing that row, and accepts no
split other than TRAIN or VALIDATION. It never accesses `PROSPECTIVE_MAGICSCORE`
or a provider.

## Frozen candidates

`GLOBAL_CLASS_FREQUENCY` predicts TRAIN outcome frequencies for every validation
row. `HISTORICAL_CLOSING_MARKET_BASELINE` uses the frozen
`proportional-devig-component-median-renormalized-v1` probability vector without
outcome tuning. It describes closing price performance, not a prospective 12-hour
or 6–30-hour decision point.

`FOOTBALL_LOGISTIC_V1` is multinomial logistic regression (`lbfgs`, L2, `C=1.0`,
maximum 1,000 iterations). `FOOTBALL_GB_V1` is scikit-learn histogram gradient
boosting (learning rate 0.05, 100 iterations, 15 leaf nodes, minimum leaf size 30,
L2=1.0, seed 20260913). There is no parameter search and no calibration fitting.
If the two football candidates disagree, the next-stage baseline is selected by
validation log loss, then Brier score, calibration, stability, and simplicity.

Both football models use the same numeric, football-only schema. For home and away
teams it includes prior points, goals for, goals against, and derived goal
difference over last 3, 5, and 10 matches and season-to-date. It also includes the
same four summaries for the target-relevant same-venue window (home team's prior
home matches; away team's prior away matches), plus window match counts. All source
matches have kickoff strictly before the target. Separate win/draw/loss proportions
are not present in the frozen HIST2 matrix and are omitted rather than reconstructed
from a second input. H2H, standings, xG, other optional match statistics, target
lineups/injuries/statistics, and every market field are excluded.

Missing numeric values are handled by a TRAIN-fitted median imputer with missingness
indicators. Logistic features are then standardized using TRAIN-fitted parameters.
The gradient booster uses the same TRAIN-fitted imputed representation. No row is
dropped for optional-feature missingness. Preprocessors are applied to VALIDATION
without refitting.

## Evaluation and reproducibility

Primary metrics are multiclass log loss and summed-class multiclass Brier score:
the match mean of `sum_k((p_k - y_k)^2)`. Log loss uses epsilon `1e-15` only inside
the logarithm. Secondary metrics are accuracy, per-class precision and recall,
confusion matrix, predicted-class distribution, and mean probability vector.
Calibration uses ten fixed equal-width probability bins per class and reports
class-wise ECE plus their macro mean. Reported probabilities are otherwise
unchanged.

There is no random shuffle and no tuning split because both model configurations
are predeclared. Any future tuning must use an earlier/later chronological split
inside TRAIN and record every candidate. EXP1 records package versions, configuration,
input/ID/schema/prediction hashes, and a reconciling manifest. Outputs live under
`research/output/exp1/`; large artifacts remain gitignored.

## Results

The first frozen run completed with 45,861 TRAIN and 12,118 VALIDATION rows.
HISTORICAL_TEST remained sealed (zero labels loaded and zero metrics computed), and
the B2 prospective cohort was not accessed.

| Candidate | Log loss | Summed-class Brier | Accuracy | Macro ECE |
|---|---:|---:|---:|---:|
| HISTORICAL CLOSING MARKET BASELINE | 1.003379 | 0.600414 | 49.99% | 0.01075 |
| FOOTBALL_GB_V1 | 1.031729 | 0.619577 | 47.66% | 0.01032 |
| FOOTBALL_LOGISTIC_V1 | 1.035678 | 0.622484 | 47.34% | 0.00945 |
| GLOBAL_CLASS_FREQUENCY | 1.076142 | 0.651112 | 43.45% | 0.00345 |

The rankings are identical for log loss, Brier, and accuracy: closing market,
gradient boosting, logistic regression, then global prior. The market result is
the expected principal benchmark and is not evidence about a prospective 6–30h
decision point. Both football-only models improve meaningfully over the TRAIN
prior, demonstrating predictive information in the lagged football features.

Calibration is broadly reasonable in ten-bin aggregate. Logistic has the lowest
football-model macro ECE, while gradient boosting has the better primary scores.
Argmax class decisions are highly asymmetric: gradient boosting recall is 84.94%
HOME, 0.49% DRAW, and 36.13% AWAY; logistic recall is 83.63%, 0.06%, and 37.36%.
This does not mean draw probabilities are zero—the models assign average DRAW
probability 0.2646 and 0.2662—but DRAW is rarely the largest of three probabilities.
This is an important next-stage diagnostic, not a reason to tune thresholds in EXP1.

All 12,118 validation matches have the frozen closing vector. Core last-3/5/10
result/goal features are complete. Missingness is limited to early season-to-date
windows (300 validation rows; 2,360 cells) and was handled by the predeclared
TRAIN-median plus indicator policy. No optional statistics were used and no rows
were discarded.

The selected next-stage football baseline is `FOOTBALL_GB_V1`, based on its lower
validation log loss and Brier with only a small calibration tradeoff versus the
simpler logistic model. A complete replay produced byte-identical validation
predictions and identical array, ID, and schema hashes. No leakage was detected.
The compact evidence is in `bv002b_exp1_measurements_20260913.json`; detailed
gitignored output is in `research/output/exp1/`.

Verification passed: 20 targeted EXP1 tests and 273 broader safe tests using
isolated in-memory SQLite with both requests and urllib HTTP blocked. Migration
drift reported no changes. The full deterministic EXP1 replay also passed.

**BV-002B-EXP1 BASELINE READY.** The exact recommended next task is
`BV-002B-EXP2 — freeze next-stage diagnostics and the one-time historical-test
evaluation protocol for FOOTBALL_GB_V1`, retaining logistic regression as a
simplicity reference and keeping HISTORICAL_TEST sealed until that protocol is
reviewed and explicitly authorizes one evaluation.

> Historical-status note (September 13, 2026): EXP2 subsequently established that
> GB_V1's implicit `early_stopping="auto"` used a randomized TRAIN-internal split,
> contrary to this experiment's declared no-random-split contract. GB_V1 is therefore
> `CONTRACT_INVALIDATED` for model selection. Its metrics above remain unchanged
> historical evidence. See `bv002b_exp2_diagnostics_and_test_protocol.md` and the
> corrected, separately versioned GB_V2 experiment in
> `bv002b_exp1r1_corrected_baselines.md`.
