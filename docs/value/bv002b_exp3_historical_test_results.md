# BV-002B-EXP3 — one-time historical-test results

## Frozen protocol and success criteria

The committed EXP2R1 protocol hash is
`21e04604c1f8fbd22b56947d029f834330f99d5b8d43ee7f53f27b75ae845768`.
The authorized models were exactly global TRAIN+VALIDATION class frequency,
historical closing market consensus, unchanged `FOOTBALL_LOGISTIC_V1`, and
unchanged `FOOTBALL_GB_V2`. Preprocessing and both football models were refitted
on TRAIN+VALIDATION only: 45,861 + 12,118 = 57,979 rows. There was no tuning,
calibration fit, feature selection, class weighting, or post-result model change.

The success criteria frozen before opening were:

- GB_V2 must beat global prior on both log loss and summed-class Brier.
- GB_V2 minus logistic must be no greater than 0.010 on either primary metric.
- GB_V2 log loss must be at most 1.062940611599.
- GB_V2 Brier must be at most 0.650390061546.
- GB_V2 macro ECE must be at most 0.05.
- Test identity, fit scope, probabilities, artifacts, and sealing checks must pass.
- GB_V2 is not required to beat the closing market.

## Opening record

**HISTORICAL_TEST OPENED ONCE** at `2026-09-13T19:09:26.809566+00:00`.
The authorized loader parsed each of the 16,896 test rows once after all preflight
checks and TRAIN+VALIDATION refits completed. Test ID hash was
`245282aac61e2331a04b51b59b304a3b7b841664a23fa72b5c5dffeaa9f8e9eb`.
All four prediction arrays were completed and persisted before metrics were
inspected.

GB_V2 retained `early_stopping=False`, `validation_fraction=None`, exactly 100
iterations, and zero internal validation-score entries. All preprocessing fit
counts were 57,979 and test fit rows were zero.

## Aggregate results

| Model | Log loss | Summed-class Brier | Accuracy | Macro ECE |
|---|---:|---:|---:|---:|
| HISTORICAL CLOSING MARKET BASELINE | 1.001371 | 0.598706 | 50.43% | 0.01041 |
| FOOTBALL_GB_V2 | 1.033680 | 0.620918 | 47.49% | 0.00715 |
| FOOTBALL_LOGISTIC_V1 | 1.037435 | 0.623321 | 47.57% | 0.00790 |
| GLOBAL_CLASS_FREQUENCY | 1.074215 | 0.649813 | 43.78% | 0.00187 |

Log-loss and Brier rankings were market, GB_V2, logistic, then global prior.
Accuracy ranked market, logistic, GB_V2, then global prior. Accuracy remained a
secondary measure.

GB_V2 improved on global prior by 0.040535 log loss and 0.028895 Brier. It improved
on logistic by 0.003755 log loss and 0.002403 Brier, so the modest validation
complexity advantage survived the later period. Closing market remained better
than GB_V2 by 0.032309 log loss and 0.022212 Brier, as expected.

Relative to validation, GB_V2 changed by +0.000739 log loss, +0.000528 Brier,
+0.156 percentage points accuracy, and -0.003175 macro ECE. Logistic changed by
+0.001757, +0.000837, +0.225 percentage points, and -0.001555. Market changed by
-0.002008, -0.001708, +0.440 percentage points, and -0.000335. There was no
material temporal degradation.

## Class, season, and league diagnostics

GB_V2 class results were:

| Actual | N | Mean true probability | NLL | Brier | Argmax hit | Precision / recall |
|---|---:|---:|---:|---:|---:|---:|
| HOME | 7,397 | 0.473898 | 0.783318 | 0.442813 | 84.18% | 48.61% / 84.18% |
| DRAW | 4,483 | 0.270076 | 1.319226 | 0.831583 | 0.58% | 27.37% / 0.58% |
| AWAY | 5,016 | 0.337472 | 1.147679 | 0.695287 | 35.31% | 44.37% / 35.31% |

DRAW remained almost never the argmax while receiving about 27% probability; no
threshold or class rule was changed.

GB_V2 season log loss / Brier was 1.032418 / 0.619927 in 2023/24 (N=5,646),
1.031863 / 0.619784 in 2024/25 (N=5,715), and 1.036842 / 0.623100 in 2025/26
(N=5,535). It beat logistic on both primary scores in every season. The closing
market remained best in every season.

Thirty-two leagues met N>=100, covering 16,705 rows (98.87%). GB_V2 beat logistic
on log loss in 25 leagues and lost or tied in seven. The N-weighted deltas were
-0.003708 log loss and -0.002371 Brier; median league deltas were -0.003092 and
-0.002533. Best was ROU (-0.015635 log loss); worst was SP1 (+0.004534). No severe
league-specific instability appeared.

## Frozen gate result and research state

All eight gates passed: both global-prior signal gates, both logistic complexity
gates, both validation-generalization limits, calibration, and integrity/sealing.
The result demonstrates durable predictive information in the frozen football-only
model and acceptable probability generalization into later historical seasons. It
does not demonstrate profitability, bookmaker superiority, production readiness,
or betting suitability.

HISTORICAL_TEST is now formally **SPENT_FOR_MODEL_SELECTION = TRUE**. It remains
valid for this historical report but must not be treated as untouched evidence or
used iteratively for future model generations. BV-002B2 prospective outcomes were
not accessed and remain the strongest future validation layer.

Verification passed 16 focused EXP3 tests. The persisted prediction artifact
reconciled all 16,896 unique IDs, probability sums, and every stored metric without
retraining or rereading the source test matrix. Migration drift reported no changes
and the Git whitespace check passed.

**BV-002B-EXP3 HISTORICAL GENERALIZATION PASSED.**
