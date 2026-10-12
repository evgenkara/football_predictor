# BV-002B-EXP2R1 — corrected-model diagnostics and historical-test protocol

Protocol frozen September 13, 2026, before EXP2R1 diagnostic fitting or inspection
of validation slices. Validation observations will be appended after the frozen run;
the future HISTORICAL_TEST protocol below must not be changed in response to its
eventual results.

## Frozen diagnostic protocol

EXP2R1 diagnoses the unchanged `FOOTBALL_GB_V2` and unchanged
`FOOTBALL_LOGISTIC_V1` using the 12,118-row VALIDATION split. It also uses the
unchanged historical closing consensus as an external benchmark. No model,
feature, hyperparameter, probability, class weight, calibration, or decision rule
is changed. The 45,861-row TRAIN split may be used only for distribution summaries
and a separate descriptive permutation-importance fit.

The candidate gate first requires exact agreement with EXP1R1: 50-feature schema
hash `4681dd504f2e07da3035b1f263478f40413d3c2b5a2e3d2eb00ef77e3b08d678`,
GB_V2 estimator-parameter hash
`bf44d0dc694769a86bb22c6112669fcf73bf5f8b6ba7e22b82286fa2a51495c4`,
model-config hash
`a057a37704cf87bd1ed957bce941ec39a6e62ff9744fe93e0a9a2d35d51284c0`,
HOME/DRAW/AWAY class order, TRAIN-median imputation with indicators, seed
20260913, and the frozen TRAIN and VALIDATION identities. Any mismatch stops the
run before interpretation.

Paired bootstrap uses 5,000 resamples of the validation matches, seed 20260913,
and identical sampled indices for both members of every comparison. Deltas are
GB_V2 minus comparator. It reports the observation, bootstrap median, percentile
90% and 95% intervals, and fraction below zero for log loss and summed-class
Brier. Closing-market deltas are descriptive; GB_V2 need not beat the market.

Temporal slices are fixed before inspection at 2021-07-01 through 2022-06-30 and
2022-07-01 through 2023-06-30 UTC. League reporting uses every validation league
with at least 100 rows; no observed league may be removed. Confidence bins are
`<0.40`, `0.40–0.50`, `0.50–0.60`, `0.60–0.70`, `0.70–0.80`, and `>=0.80`.
Calibration uses ten equal-width class-wise reliability bins, ECE, macro ECE, and
maximum occupied-bin absolute deviation. No calibrator or calibration regression
is fitted.

All 50 feature missingness rates are compared. An absolute TRAIN-to-VALIDATION
change of at least 0.05 is the predeclared material flag. Distribution summaries
report medians, IQRs, missingness, and standardized mean shift; absolute shift at
least 0.20 is a descriptive flag, not a feature-selection rule.

Permutation importance is descriptive and cannot select features. An unchanged
GB_V2 pipeline is fitted to the chronologically earliest 80% of TRAIN and scored
on the chronologically latest 20%. It uses seed 20260913, three permutations per
broad window family and one per individual feature, with log-loss increase as the
importance measure. VALIDATION, HISTORICAL_TEST, and BV-002B2 are excluded.

GB_V2 remains the single candidate if both aggregate primary scores beat logistic,
more than half of paired bootstrap resamples favor it on each primary score, no
yearly slice is worse than logistic by more than 0.010 on either primary score,
no supported league is worse by more than 0.100 log loss, macro ECE is at most
0.05, and the contract/leakage/reproducibility audits pass. These are diagnostic
stability gates, not performance tuning. GB_V1 is permanently ineligible.

## Frozen future HISTORICAL_TEST protocol

HISTORICAL_TEST remains sealed in EXP2R1. Its outcome-blind identity is 16,896
rows, 2023-07-01 through 2026-06-27, with ID hash
`245282aac61e2331a04b51b59b304a3b7b841664a23fa72b5c5dffeaa9f8e9eb`.
Only the existing safe projection of match ID, kickoff, and division may be checked.
No label, prediction, outcome distribution, or model metric may be read or created.

The future one-time evaluation will refit unchanged specifications on
TRAIN+VALIDATION only. Preprocessing is fitted on TRAIN+VALIDATION only; there is
no tuning after refit. The global prior uses TRAIN+VALIDATION class frequencies,
closing consensus requires no fit, and the football models are fitted once before
the single test prediction/evaluation pass.

The model list is exactly:

1. `GLOBAL_CLASS_FREQUENCY`
2. `HISTORICAL_CLOSING_MARKET_BASELINE`
3. `FOOTBALL_LOGISTIC_V1`
4. `FOOTBALL_GB_V2`

Primary metrics are multiclass log loss and mean summed-class Brier. Secondary
metrics are accuracy, macro ECE, class-wise precision/recall, confusion matrix,
and class-wise reliability calibration. There is no ROI, betting simulation,
threshold, or profitability analysis.

The predeclared success criteria are all of the following:

- GB_V2 test log loss and Brier each beat the refitted global class-frequency prior.
- Relative to logistic, GB_V2 is not worse by more than 0.010 log loss and is not
  worse by more than 0.010 Brier.
- GB_V2 test log loss is at most 1.062940611599 and Brier at most 0.650390061546,
  exactly the EXP1R1 validation values plus the 0.030 investigation allowance.
- GB_V2 test macro ECE is at most 0.05.
- All sealing, identity, fit-scope, probability, and artifact checks pass.

GB_V2 is not required to beat the closing market. Failure of a threshold requires
explicit investigation and prevents an unqualified generalization-success claim;
it must not trigger post-test model changes disguised as the same experiment.

A reserved `run_bv002b_exp3` command provides the future access boundary. It must
refuse without the exact `--authorize-historical-test` flag and remains deliberately
inactive even with that flag until the next dedicated task implements the committed
protocol. EXP2R1 has no historical-test authorization option.

BV-002B2 remains wholly isolated: no prospective outcome, feature tuning, model
selection, calibration tuning, or threshold tuning is permitted. Historical-test
evidence will not replace prospective evaluation.

## Validation observations

The frozen run reconciled 45,861 TRAIN and 12,118 VALIDATION rows. GB_V2 retained
its EXP1R1 scores and beat logistic by 0.002737 log loss and 0.002094 summed-class
Brier. A 5,000-draw paired bootstrap gave the following GB_V2-minus-logistic
results:

| Metric | Observed | Median | 90% interval | 95% interval | Resamples favoring GB_V2 |
|---|---:|---:|---:|---:|---:|
| Log loss | -0.002737 | -0.002719 | [-0.004617, -0.000904] | [-0.004982, -0.000522] | 99.26% |
| Brier | -0.002094 | -0.002084 | [-0.003323, -0.000902] | [-0.003562, -0.000649] | 99.70% |

Against the closing market, GB_V2 was worse by 0.029562 log loss and 0.019976
Brier; all 5,000 paired resamples favored the market on both metrics. This is an
expected benchmark gap and does not invalidate the football signal.

### Temporal and league stability

GB_V2 beat logistic on both primary metrics in both predeclared yearly slices.
In 2021/22 (N=6,105), its deltas were -0.001983 log loss and -0.001416 Brier;
in 2022/23 (N=6,013), they were -0.003502 and -0.002782. GB_V2 log loss was
1.039655 then 1.026123, while logistic was 1.041638 then 1.029626 and market was
1.007627 then 0.999065. The improvement therefore was not confined to one year.

Thirty leagues met the predeclared N>=100 threshold, representing 11,819 rows
(97.53% of validation). GB_V2 beat logistic on log loss in 20 and lost or tied in
10. The N-weighted league delta was -0.002761 and median league delta -0.004691.
The corresponding Brier deltas were -0.002100 weighted and -0.002634 median.
The best supported slice was SC0 (-0.019899); the worst was POL (+0.018318), well
inside the predeclared +0.100 pathology limit. The five largest leagues represented
29.52% of validation, so no small set dominated the aggregate result.

### Outcome and DRAW behavior

GB_V2's class-conditional mean true probabilities / negative log likelihood /
summed Brier were HOME 0.477605 / 0.778323 / 0.439081, DRAW 0.270271 / 1.321585 /
0.833585, and AWAY 0.340064 / 1.142758 / 0.691529. Versus logistic, GB_V2 improved
HOME and AWAY scoring but was slightly worse on DRAW. Weighted by class frequency,
HOME and AWAY gains more than offset the DRAW difference. Argmax hit rates were
84.29% HOME, 0.64% DRAW, and 35.82% AWAY.

GB_V2's DRAW probability averaged 0.264844 (median 0.272285; p10/p25/p75/p90
0.208300/0.245401/0.293267/0.310201). It averaged 0.270271 on actual draws and
0.262823 otherwise. DRAW was highest only 0.55% of the time but second-highest
58.81%; its mean gap below the top probability was 0.215081. Logistic showed the
same geometry: mean 0.266205, highest 0.06%, second-highest 56.62%. Market DRAW
was highest 0.41% and second-highest 70.09%. DRAW ECE was 0.01328 for GB_V2,
0.01041 for logistic, and 0.00539 for market. The very low DRAW argmax recall is
therefore consistent with three-way ranking—meaningful DRAW mass usually sits
below HOME or AWAY—not a class-order or probability implementation defect.

### Confidence and calibration

For GB_V2, empirical accuracy rose monotonically across the six confidence bins:
36.55%, 43.81%, 53.09%, 65.77%, 74.36%, and 80.15%, with respective counts
2,640, 5,401, 2,592, 964, 390, and 131. Mean confidence tracked accuracy closely
through 0.70–0.80; the >=0.80 bin was somewhat overconfident (mean 0.8385 versus
accuracy 0.8015) but small. These are calibration diagnostics, not betting rules.

GB_V2 macro ECE remained 0.01033, with HOME/DRAW/AWAY ECE
0.00824/0.01328/0.00946. Logistic macro ECE was 0.00945 and market 0.01075.
Maximum raw occupied-bin deviations were 0.1892, 0.8434, and 0.0990 respectively,
but the two large football-model maxima came from extremely sparse tail bins
(including one observation for logistic), not broad calibration regions. Aggregate
ECE and populated central bins show no severe calibration defect; no calibrator
was fitted.

### Shift, missingness, importance, and leakage

Aggregate missing/imputed cells were 0.3843% in TRAIN and 0.3895% in VALIDATION.
No feature crossed the predeclared five-percentage-point missingness threshold;
the largest change was only +0.0545 percentage points in home season-to-date
features. No feature crossed the absolute 0.20 standardized-shift flag. The largest
standardized mean shift was 0.06869 for home same-venue match count, followed by
0.06823 for home last-10 match count. Medians and IQRs were correspondingly stable.

The TRAIN-internal importance fit used 36,688 earlier TRAIN rows and 9,173 later
TRAIN rows, executed all 100 iterations with early stopping disabled, and used
zero validation or test rows. Window-family log-loss increases were season-to-date
0.03985, last-10 0.00914, last-5 0.00136, same-venue 0.00127, and last-3 0.00059.
The top individual features were home and away season-to-date goal difference
(0.01125 and 0.00883), then home last-10 goal difference (0.00293). No target,
same-kickoff, market, or suspicious near-perfect proxy appeared.

The feature construction audit again confirmed strictly prior kickoffs, exclusion
of target match IDs/scores/stats and future events, no standings, target lineups or
injuries, and no market probabilities in either football model. VALIDATION never
entered fitting or preprocessing. HISTORICAL_TEST labels remained unread, no test
predictions or metrics were created, and BV-002B2 was not accessed.

All predeclared candidate gates passed. The immutable candidate-spec hash is
`02acf26fa03ff188e3561b5cf8ab1d609b918d4ee79c90c2e7103772011a0e05`; the
future-test protocol hash is
`21e04604c1f8fbd22b56947d029f834330f99d5b8d43ee7f53f27b75ae845768`.
An independent full replay produced a byte-identical artifact directory. The
single frozen football candidate is `FOOTBALL_GB_V2`.

Verification passed 25 targeted EXP2R1 tests and 329 broader safe tests using
isolated in-memory SQLite. Migration drift reported no changes, and the Git
whitespace check passed. The live SofaScore smoke-test module is intentionally outside the
safe suite; an attempted broader discovery reached that module, but network DNS
was blocked and no provider response or data was obtained.

**BV-002B-EXP2R1 HISTORICAL TEST PROTOCOL FROZEN.**
