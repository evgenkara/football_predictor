# ML-003C — High-confidence policy robustness audit v1

Status: `CANDIDATE_POLICY_ROBUSTNESS_AUDIT`. Policy:
`core_v1_conf075_candidate_v1`, CORE Logistic maximum H/D/A probability **>= 0.75**.
The threshold was discovered on validation-2024 in ML-003B. ML-003C is a robustness
audit, **not an independent test or independent confirmation of 80% accuracy**.
No automatic production-readiness or freeze decision is made.

## Fixed methodology and scope

Use the existing CSV, TRAIN 2020-01-01 through 2023-12-31 and VALIDATION
2024-01-01 through 2024-12-31, inclusive UTC dates. The command enforces these exact
periods in addition to ML-003B's temporal guards. 2025 remains locked.
`global_1x2_baseline.fit_probabilities` is shared by ML-003B and ML-003C: unchanged
CORE/Elo feature registry, train-fitted median imputer and standard scaler,
Logistic parameters, class order and convergence failure behavior. Each model is
fitted once. No per-month, league or segment refits. All audit masks use the same
validation rows and immutable probability arrays. Elo accuracy uses the exact
CORE-selected positions, irrespective of Elo confidence; the ordered selected ID
SHA-256 digest identifies that selection without dumping match records.

The internal constant `THRESHOLD = 0.75` is deliberately not configurable through
the command or audit function. Confidence bands [0.75,0.80), [0.80,0.85),
[0.85,0.90), [0.90,1.00] are diagnostics, not threshold search. No best band is
reported. No threshold tuning, Logistic C tuning, feature changes, calibration
fitting, STATS/xG, draw/home/favorite filtering, or month/competition exclusions
are permitted. Potential changes belong only to future research.

## Interpretation and report conventions

All coverage, accuracy, shares and confidence values are fractions, not percent.
Wilson uses deterministic z=1.959963984540054, a two-sided nominal 95% binomial
score interval without continuity correction. Football matches are not perfectly
independent; the interval does not correct selection bias or team/league/time
clustering and is not proof of an independently validated 80% success rate.

Every UTC month and all four quarters appear, including empty ones. Empty
selection metrics and intervals are JSON null. Monthly min/max/unweighted mean
and accuracy comparisons use only months with defined accuracy; the count of
those months is explicit. The low-selection-month count includes empty months.
Annual accuracy weights by selected matches.

Predicted H/D/A accuracy is precision; actual H/D/A counts are selected support.
Confusion matrix rows are actual H/D/A and columns predicted H/D/A. Error-type
shares divide by total incorrect selections. Calibration gap is actual accuracy
minus mean confidence (negative indicates overconfidence), including each band.

Competition ranking groups by canonical tournament_id, sorted by selected count
then ID; names come from CSV. Top 20 rows include total validation denominators.
Concentration uses all represented tournaments, not just the displayed rows.
Competition selected < 100 is low support: do not infer accuracy differences for
small tournaments. Team ranking is involvement, not a performance ranking: each
selected match contributes once to each team. Team shares divide by selected
matches, so top-5/top-10 sums can exceed 100% (maximum 200%). Stable canonical IDs
are grouping keys; if names vary, the first chronological CSV name is displayed.

History masks reuse `global_1x2_baseline.history_masks` exactly: all_rows;
cold_limited_history if either prior-match count < 5; mature_history is its
complement. No history definition changes. Invalid/missing canonical metadata
stops the audit rather than querying PostgreSQL or silently dropping matches.

CSV-only operation; no dataset rebuild, DB access, external requests, model
serialization or per-match dump. JSON creation is exclusive: existing reports
are not overwritten. The full report is generated on execution, not populated
with the supplied rounded ML-003B numbers.

## Review and holdout

After a satisfactory audit and explicit review, the policy may be frozen.
The final holdout must be evaluated **once, after freeze**. ML-003C never opens
or evaluates the 2025 holdout. No audit-driven changes are implemented here.

```bash
python manage.py audit_global_1x2_policy \
  --dataset datasets/ml003b_core_train2020_2023_validation2024.csv \
  --train-from 2020-01-01 --train-to 2023-12-31 \
  --validation-from 2024-01-01 --validation-to 2024-12-31 \
  --output artifacts/ml/ml003c_core_conf075_robustness.json
```

Safe tests use synthetic data, SimpleTestCase DB protection and blocked socket/DNS:

```bash
.venv/bin/python manage.py test tests.safe.test_high_confidence_policy_audit \
  tests.safe.test_global_1x2_baseline tests.safe.test_feature_registry \
  --settings=config.settings_test
```
