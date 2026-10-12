# BV-002B-EXP2 — diagnostics and historical-test protocol audit

Evidence date: September 13, 2026. EXP2 stopped before validation slice analysis
after detecting a statistical-contract defect in `FOOTBALL_GB_V1`. This document
separates the defect observed during safety review from the historical-test protocol
that was deliberately **not** frozen.

## Observed EXP1 correctness defect

EXP1 declared GB_V1 as a fixed 100-iteration histogram gradient booster with no
random data shuffle or tuning split. Its code did not explicitly set
`early_stopping`. In scikit-learn 1.9.0, the default is `early_stopping="auto"`;
for more than 10,000 rows it enables early stopping and calls a randomized
`train_test_split` using `validation_fraction=0.1`.

The effective behavior was reproduced using TRAIN only:

- 45,861 rows entered the pipeline;
- early stopping was enabled;
- approximately 4,586 TRAIN rows formed the internal randomized validation split;
- fitting stopped at 60 iterations rather than the declared 100;
- 61 validation-score entries were produced;
- random seed 20260913 made the result reproducible, but did not make the split
  chronological.

This did not leak EXP1 VALIDATION, HISTORICAL_TEST, or prospective data into fitting.
The published validation metrics therefore remain measurements of the actual
reproducible GB_V1 object. However, the fitted procedure conflicts with the frozen
EXP1 training contract. It cannot be treated as the clean no-shuffle candidate
needed for a one-time test opening.

Per the EXP2 stop rule, no temporal, league, DRAW, confidence, calibration,
distribution-shift, feature-importance, or bootstrap interpretation was performed.
Running those diagnostics now would deepen selection around a candidate whose
training definition must first be corrected. No alternative model or configuration
was tried, and the existing EXP1 results were not optimized or rewritten.

## Candidate and protocol decision

`FOOTBALL_GB_V1` is not frozen for HISTORICAL_TEST. No replacement candidate is
selected in EXP2, and no one-time historical-test protocol is frozen. The proposed
TRAIN+VALIDATION refit policy and success thresholds remain unadopted until a
corrected, explicitly named EXP1 version is run and diagnosed.

The required correction must create a new model/version; it must not silently
change GB_V1. It should explicitly choose one of:

1. `early_stopping=False`, preserving a deterministic fixed 100-iteration fit; or
2. a predeclared chronological TRAIN-internal early-stopping procedure.

The choice must be frozen before recomputing validation metrics. The corrected
EXP1 must rerun the global prior, closing market, unchanged logistic reference, and
new GB version on the same TRAIN/VALIDATION boundary, refresh prediction/config
hashes, and repeat leakage/reproducibility tests. No broad model search is permitted.

## Sealed data status

HISTORICAL_TEST remains sealed. EXP2 created only an outcome-blind identity manifest
by extracting an allowlist of match ID, kickoff, and division fields without JSON
parsing any historical-test row. The manifest contains row count, ID hash, date
range, league counts, input hash, and schema compatibility only. It contains no
labels, outcome distribution, predictions, or metrics.

The EXP2 command has only `--build` and `--report`. It has no historical-test
authorization flag, and no future test-opening command was implemented. BV-002B2
prospective rows and outcomes were not accessed.

Verification passed: 14 targeted fail-closed EXP2 tests and 287 broader safe tests
against isolated in-memory SQLite with requests and urllib HTTP blocked. A complete
EXP2 replay produced identical artifact hashes. Migration drift reported no changes.

## Decision

**BV-002B-EXP2 NOT READY FOR HISTORICAL TEST.**

Exact next task: **`BV-002B-EXP1R1 — Correct the GB early-stopping/no-shuffle
contract, freeze the changed estimator under a new model version, and rerun the
controlled TRAIN/VALIDATION historical baseline while HISTORICAL_TEST and BV-002B2
remain sealed.`**
