# HGB COMPACT V1 final-holdout protocol — ML-006A

Protocol: `magicscore_1x2_hgb_compact_v1`

Status: `FROZEN_FOR_FINAL_HOLDOUT`

This freeze makes accidental changes to the methodology detectable before the
single final holdout. It is neither production readiness nor validation on the
final holdout. ML-006A records a protocol only: no model training, research dataset
evaluation, 2025 data read, PostgreSQL access, provider request or model persistence.

## Frozen methodology

The machine-readable authority is
[`magicscore_1x2_hgb_compact_v1.freeze.json`](../../artifacts/ml/protocols/magicscore_1x2_hgb_compact_v1.freeze.json).
Dataset schema is `global_api_football_v1`; the registry is
`global_api_football_feature_registry_v1`. The ordered 130 CORE features come from
`global_1x2_baseline.feature_sets()`. The 18 summaries use ML-004C's existing
`coverage_signal_audit.coverage_structure()`, `compact_definitions()` and
`compact_features()` under `core_compact_coverage_v1`: 148 model features in total.
The manifest records ordered features, source-count structure, declarative recipe
and deterministic hashes. Feature formulas remain in their authoritative services.

The model is the exact ML-005A `nonlinear_challenger.make_hgb()` recipe:
`sklearn.ensemble.HistGradientBoostingClassifier`, loss `log_loss`, learning rate
0.05, 200 iterations, 31 maximum leaf nodes, minimum 100 samples per leaf,
L2 regularization 1.0, `early_stopping=False`, `random_state=0`,
`categorical_features=None`, `class_weight=None`. All 21 effective parameters,
including otherwise implicit defaults, were obtained from the installed unfitted
estimator and matched the existing ML-005B report. They are stored in the manifest;
no parameters were changed. Runtime: sklearn 1.9.0, NumPy 2.5.2, pandas 3.0.5.
Native NaN handling, numeric features, no scaler/imputer or calibration, no sample
weighting, and the existing single-thread fit recipe are frozen.

Target is 1X2, probability order **H, D, A**. Predict by argmax (the first maximum
in this order on ties). There is no class weighting, draw rule or exclusion of D.
The only high-confidence criterion is **max predicted probability >= 0.75**.
No maturity, competition, team, HOME-only, AWAY-only, no-draw or stats-availability
filter is permitted. These are diagnostics, never changes to the selected population.

## Intended final periods and endpoints

Both intervals are UTC, start inclusive and end exclusive:

| Period | Start | End |
| --- | --- | --- |
| Final train | 2020-01-01T00:00:00Z | 2025-01-01T00:00:00Z |
| Final holdout | 2025-01-01T00:00:00Z | 2026-01-01T00:00:00Z |

These are date declarations only. **2025 remains locked and untouched.**

Primary model metrics on the entire final holdout: multiclass log loss, Brier,
accuracy, balanced accuracy and ECE. Brier is the existing mean sum of squared
H/D/A errors without division by three. ECE retains existing fixed bins
(0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 1.00) and weights each absolute
accuracy-minus-confidence gap by bin coverage.

For the fixed >=0.75 policy, report selected n, coverage, accuracy, nominal Wilson
95% CI, mean confidence, predicted H/D/A composition and actual H/D/A composition.
The descriptive goal is accuracy around or above 0.80. It is not a behavioral
filter or an excuse to suppress a result. Report the final result whatever it is,
including empty selections with existing null-metric semantics. Wilson intervals
are nominal; dependence between matches limits inference.

Allowed secondary diagnostics are confidence bins, monthly and quarterly fixed
0.75 results, mature versus cold history, stats-history available versus
unavailable, competition concentration, draw diagnostics, per-class
precision/recall/F1 and confusion matrix. Confidence tables and ECE reuse the
existing helpers and constants. History is cold iff either prior-match count is
<5; mature is its complement (`global_1x2_baseline.history_masks`). Stats history
is available iff any registered statistics coverage count is >0
(`stats_value_decomposition.stats_available`). None may redefine primary metrics.

## Existing development evidence (not recomputed)

Source: [`ml005b_hgb_walk_forward_robustness.json`](../../artifacts/ml/ml005b_hgb_walk_forward_robustness.json).
Before extracting evidence, the loader requires `final_test.locked == true`,
`evaluated == false`, `features_read == false`, the expected development protocol,
only 2022–2024 folds, and period/observed-kickoff boundaries strictly before the
final data (the exclusive development end may equal 2025-01-01). It reads only
this fixed aggregate JSON, never the dataset path named inside it. The manifest
pins its byte SHA256 and copies the relevant factual evidence.
The original ML-005B aggregate report was locally present but untracked at the
checkpoint. ML-006A includes it unchanged so verification also works from a fresh
checkout; no predictions or metrics were regenerated.

| Year | Selected n | Coverage | Accuracy | Wilson 95% CI | Matched-coverage accuracy advantage vs Logistic COMPACT |
| --- | ---: | ---: | ---: | --- | ---: |
| 2022 | 11,248 | 0.072939 | 0.807166 | [0.79977, 0.81435] | +0.013627 |
| 2023 | 10,535 | 0.064307 | 0.814713 | [0.80718, 0.82202] | +0.005600 |
| 2024 | 11,374 | 0.066981 | 0.822929 | [0.81581, 0.82984] | +0.010825 |

The existing descriptive pool contains **33,157 selected predictions**, weighted
accuracy **0.814971 (~81.50%)**. Folds use different fitted models; this is not a
single independently confirmed final result. HGB improved log loss, Brier and ECE
against Logistic COMPACT in each fold. Matched coverage is a ranking diagnostic,
not the final selection policy.

Draw limitation: no HGB COMPACT prediction selected at >=0.75 was D in any fold;
full-population draw recall was only about 1.25%, 0.82% and 0.68%. Actual draws
remain part of the population and errors. This does not authorize excluding D.
Cold-history fixed-policy accuracy was about 77.35%, 77.82% and 81.77%, with
1,289, 1,037 and 1,097 selected predictions respectively. This limitation does
not authorize a mature-only primary policy.

All 2022–2024 evidence remains **PROVISIONAL RESEARCH RESULTS**. Historical
backfill was extending backward when those results were produced. Earlier
history can change Elo, CORE features and maturity. The development dataset
identity must never be silently substituted for the final snapshot identity.

## Required final research snapshot

Final evaluation must not run until historical-backfill readiness is explicitly
established and a final research dataset snapshot is explicitly created and
versioned. ML-006A does not create it. Its record must contain at least:

- Snapshot/version ID, dataset schema and generated_at.
- Historical archive cutoff and explicit completeness state.
- Row count and date boundaries.
- Source DB/provider semantics (canonical mappings, raw/normalized provenance,
  point-in-time feature semantics and UTC kickoff handling).
- Dataset/CSV SHA256 and sidecar/report SHA256.
- Code/git commit and feature recipe identity.

The current development archive is provisional. Snapshot creation and identity
checks are a separate future phase, not authorization to inspect 2025 now.

## Verification and future evaluator integration

Run without production configuration or DB checks:

```sh
.venv/bin/python manage.py verify_frozen_1x2_protocol --settings=config.settings_test
```

The command has no dataset, tuning, alternative-manifest, regeneration or bypass
option. It compares current schema/registry identifiers, ordered CORE and compact
identities, model class/effective parameters, policy, class order, runtime versions
and source hashes with the freeze. Metric and segment functions are source-pinned;
CORE producers, Elo, dataset exporter and registry modules are conservatively
pinned as whole modules. Even harmless source edits in those modules can fail
verification; do not silently refresh V1 hashes to make them pass. Preserve the
frozen implementation/revision for V1 and explicitly review any discrepancy.

Hash canonicalization is SHA256 of UTF-8 JSON with sorted object keys, compact
separators, ASCII escaping, no NaN, and preserved array order. Source hashes use
UTF-8 `inspect.getsource()` text. A fixed canonical manifest hash is anchored in
the verifier, so edits to policy, dates, evidence or prerequisites also fail.
This is a repository integrity check, not cryptographic protection against someone
intentionally modifying both code and its anchor. Preserve the committed freeze
and review changes through Git. There is no manifest regeneration command.

A future ML-006B evaluator must call:

```python
from predictions.services.frozen_1x2_protocol import require_final_holdout_protocol
protocol = require_final_holdout_protocol("magicscore_1x2_hgb_compact_v1")
```

It must do so before any dataset read or fit. The helper requires the exact ID
and successful verification, with no bypass. This is a necessary preflight only:
it does not authorize a run, validate a not-yet-created snapshot, unlock the final
holdout, or implement one-shot execution state. ML-006B must separately enforce
snapshot readiness and durable one-shot result recording. There is no automatic
final evaluator in ML-006A.

Once any 2025 final metrics are exposed, no threshold change may retroactively
redefine V1, no feature/model change may overwrite its result, and no exclusion
may improve its reported primary accuracy. The V1 result is permanently recorded,
including an unfavorable result. Any later model change becomes **V2** and
requires a different holdout or prospective protocol.

## ML-006A verification scope

New deterministic tests block dataset reads, DB connections, network, fitting,
prediction and model persistence. They cover manifest integrity, current-code
methodology drift, evidence locks, exact periods, policy and reusable guard.
Relevant ML-004C/005A/005B tests are restricted to synthetic helper/contract tests
without training. Legacy end-to-end tests that fit estimators are intentionally
not run under this task's no-training rule. No research metrics are recomputed.
Executed: 9 new freeze tests and 9 existing helper/contract tests (4 ML-004C,
4 ML-005A, 1 ML-005B), all passed. The latter ran with HGB/Logistic fitting,
DB connections, sockets and persistence patched to fail. Django skipped database
setup. The verifier command also passed with `config.settings_test`.

Next safe phase: establish historical-backfill readiness explicitly, then create
the versioned final research dataset snapshot. Do not evaluate the final holdout.
