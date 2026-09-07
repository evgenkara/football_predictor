# ML-004C — Coverage Signal Audit & Compact Coverage Profile

Status: **PROVISIONAL_RESEARCH_RESULT**. 2025 remains locked.

## Scope and reproducibility

The existing ML-002 CSV is read without rewriting it. TRAIN is
[2020-01-01, 2024-01-01); VALIDATION is [2024-01-01, 2025-01-01).
A timestamp-only preflight rejects any row outside these bounds before reading
features or targets. All three models use identical rows, with recorded match-ID
hashes. No DB queries, provider requests, dataset rebuild, model persistence,
threshold tuning, values, xG, PCA or supervised feature selection.

```bash
.venv/bin/python manage.py audit_coverage_signal_1x2 --settings=config.settings_test --dataset datasets/ml003b_core_train2020_2023_validation2024.csv --output artifacts/ml/ml004c_coverage_signal_audit.json
```

The command refuses to overwrite an existing report. For repeat runs supply a new
JSON output path. Test settings avoid production database configuration; the
command disables system and migration checks and does not use the ORM.

## Audited source semantics

`feature_registry.COLUMN_REGISTRY` declares exactly 192 statistics coverage
features: home/away × overall/venue × last5/last10/last20 × 16 statistics.
The audit validates this Cartesian product against both the registry and the
`football.services.point_in_time` producer, including source, role and group.
The statistics are shots, shots_on_goal, shots_off_goal, blocked_shots,
shots_inside_box, shots_outside_box, possession, corners, offsides, fouls,
yellow_cards, red_cards, goalkeeper_saves, passes, passes_accurate and passes_pct.
All 192 names and dimensions appear in `coverage_structure` in the JSON.

`rolling_features` counts non-null historical observations of each statistic
among the last W matches; it does not count the last W available statistics.
Overall means all venues; venue means home history for the home team and away
history for the away team. Counts are finite integers in [0, W]. Zero is
unavailable history, not a measured zero statistic. Windows overlap and cannot
be summed into a number of distinct matches.

The producer emits features before staging the current result. Equal-kickoff
results remain pending until the next timestamp. Summary inputs therefore retain
the existing strict historical cutoff. This source inspection does not establish
when retrospective provider records were originally ingested.

Coverage features describe availability/depth of historical normalized
statistics. They may contain useful football-history information but can also
capture provider coverage patterns. This task does not classify them as leakage
unless actual future/target information is found. No such information was found
in the inspected count construction. Historical backfill remains a limitation.

## Unsupervised audit

Only TRAIN counts enter redundancy analysis. Every unordered pair is reported
with Pearson, Spearman (average ranks for ties) and equal-row fraction. Constant
columns have undefined correlations (`null`). Exact duplicate groups use hashes
of finite count vectors. Near-identical means at least 99% and less than 100%
identical rows. Co-movement groups are connected components where both Pearson
and Spearman are at least 0.98; transitive membership does not imply every pair
exceeds the cutoff. These cutoffs describe redundancy and never select features.
Each count includes unique-value count, zero fraction and p25/median/p75.

`temporal_provider_patterns` receives only TRAIN metadata and counts. It includes
all years, year-months, tournaments ordered by volume, tournament-year cells,
tournament-season cells, team IDs and exact history-maturity segments. Each group
reports row count, percentage with history and mean normalized depth. Team tables
use the corresponding team's side and count team appearances. No separate
competition ID or provider identity is present: tournament+season is explicitly
a proxy, not an invented competition taxonomy. IDs never enter model matrices.
Aggregate raw-count and normalized-depth distributions are included.

## Frozen compact definitions

The same nine definitions are applied independently to home and away (18 total),
without consulting targets or model performance. Let C be the 96 registered
counts for one side and d_j = C_j / W_j.

| Suffix after `{side}_stats_` | Definition | Range |
|---|---|---|
| any_history | 1 if any C_j > 0, otherwise 0 | 0–1 |
| available_measurements_count | Number of positive statistic/scope/window cells | 0–96 |
| coverage_last5_mean | Mean d_j over both scopes, all 16 statistics, W=5 | 0–1 |
| coverage_last10_mean | Same, W=10 | 0–1 |
| coverage_last20_mean | Same, W=20 | 0–1 |
| coverage_overall_mean | Mean d_j over all windows/statistics, overall only | 0–1 |
| coverage_venue_mean | Same, venue only | 0–1 |
| coverage_min | Minimum d_j across all 96 cells | 0–1 |
| coverage_max | Maximum d_j across all 96 cells | 0–1 |

“Available measurements” counts cells, not distinct statistic types. Window
normalization is deterministic and needs no fitted denominator. It deliberately
combines history maturity and data availability, with prior-match counts already
present in CORE. The summaries are not claimed to be linearly independent.
Definitions and their complete source lists are stored in the JSON. They are
computed row by row at evaluation time; registry profile membership and dataset
schema are unchanged.

## Models and diagnostics

CORE has 130 features, COMPACT 148, FULL COVERAGE 322. All use the exact shared
ML-004B/ML-003B pipeline: TRAIN median imputation, TRAIN standardization and fixed
multinomial Logistic parameters. No calibration fitting or changes to the
prediction method. Every model has global accuracy, balanced accuracy, log loss,
Brier, ECE and H/D/A prediction counts. Comparisons report explicit metric deltas
and fixed-policy deltas.

Selection is exactly confidence >=0.75. Reports include n, within-population
coverage, accuracy, nominal Wilson 95% interval, mean confidence and H/D/A counts.
History segments reuse ML-003B (cold iff either prior-match count <5) and ML-004B
(stats available iff any registered count >0). Global and policy metrics are
reported for all segments and all four UTC validation quarters; all twelve UTC
months are retained, including empty selections. No rows are excluded.
Tournament concentration includes all represented tournaments and top1/5/10
selection shares, plus per-tournament selected and correct counts for checking
whether aggregate gains are concentrated.

Runtime records fit and evaluation time for every model, summary transformation,
audit and loading costs. Per-model peak RSS is the cumulative process high-water
mark observed after that model, not independently attributable memory; evaluation
includes prediction and diagnostics. No unsupported model-memory comparison is
made from these cumulative RSS measurements.

## Validation performed

Synthetic tests use `SimpleTestCase` (database access forbidden) with socket/DNS
and model-persistence blockers. Coverage includes deterministic registry discovery,
count-only row-local summaries, known redundancy/correlation fixtures, team-side
metadata aggregation, identical model rows, actual Logistic parameters and
TRAIN-only imputer/scaler statistics, fixed threshold boundaries, monthly and
quarterly grouping, tournament concentration, reused history definitions, 2025
rejection before feature loading, valid JSON and no report overwrite.

```bash
.venv/bin/python manage.py test tests.safe.test_coverage_signal_audit tests.safe.test_stats_value_decomposition tests.safe.test_core_vs_stats tests.safe.test_global_1x2_baseline tests.safe.test_high_confidence_policy_audit tests.safe.test_feature_registry --settings=config.settings_test --verbosity=1
```

The final six-module regression suite passed all 53 tests, including all 7
ML-004C tests. The full CSV run completed successfully; CORE and FULL COVERAGE
metrics reproduce ML-004B within 1e-10 and both period match-ID hashes match.
Pandas emitted a non-fatal DataFrame fragmentation performance warning when
adding metadata to the loaded frame. It does not change feature values.

## Observed result on the requested CSV

TRAIN: 538,503 rows; VALIDATION: 169,809 rows; ignored: 0. Runtime: 702.69 seconds.

**The 18 semantic summaries preserve essentially all observed coverage signal.**
COMPACT improves all reported global metrics relative to CORE and slightly
improves them relative to FULL COVERAGE. Fixed-policy accuracy is 0.02994
percentage points below FULL COVERAGE, with 17 more selections. This supports
compact coverage as an interpretable research candidate, not a production
promotion or proof of equivalence. Definitions were not revised after evaluation.

### Redundancy and coverage patterns

The 192 counts have 180 distinct TRAIN vectors. All 12 exact duplicate pairs
are `passes` / `passes_accurate`,
one per side/scope/window. There are 180 non-exact near-identical pairs and
56 co-movement components at the predefined correlation cutoffs. This is strong
redundancy, but not evidence that the matrix has only 18 independent dimensions.
The compact experiment tests semantic compression rather than exact rank reduction.

Each column has 6–21 distinct values, zero fraction 78.06–88.94%, and
p25/median/p75 all zero. Aggregate normalized depth has mean 0.118254,
median 0, p75 0.004167 and p95 0.837240: most rows have little or no coverage,
while a minority has deep coverage.

| TRAIN year | Rows | Stats history % | Mean normalized depth |
|---|---:|---:|---:|
| 2020 | 85,000 | 27.339 | 0.132525 |
| 2021 | 135,469 | 26.431 | 0.127796 |
| 2022 | 154,211 | 24.779 | 0.108795 |
| 2023 | 163,823 | 30.209 | 0.111864 |

| Top tournaments by TRAIN volume | ID | Rows | Stats history % | Mean depth |
|---|---:|---:|---:|---:|
| Friendlies Clubs | 97 | 21,694 | 58.283 | 0.221167 |
| FA Cup | 775 | 3,354 | 20.274 | 0.116331 |
| 2. Lig | 803 | 2,694 | 31.552 | 0.014717 |
| 2. Division | 1181 | 2,532 | 0.750 | 0.000158 |
| Championship | 153 | 2,229 | 100.000 | 0.860584 |
| Primera Nacional | 48 | 2,162 | 4.949 | 0.005305 |
| League Two | 154 | 2,125 | 100.000 | 0.825577 |
| League One | 155 | 2,105 | 100.000 | 0.833393 |
| USL League Two | 560 | 2,095 | 0.000 | 0.000000 |
| Serie D | 409 | 2,056 | 38.862 | 0.022465 |

Mature-history rows have stats history in 28.804% of cases versus 5.309% for
cold/limited rows (mean depth 0.125837 versus 0.011142). Maturity matters, but
it does not explain tournament differences such as 100% in Championship,
League One and League Two versus 0% in USL League Two. Venue/overall history
can cross competitions, so a tournament with some available history need not
have its own current matches covered.

For a descriptive unsupervised association summary, the weighted variance of
group availability rates divided by overall Bernoulli variance is 0.0023 by
year, 0.0148 by year-month, 0.6241 by tournament, 0.6730 by tournament-season,
0.8071 by team, and 0.0172 by binary history maturity. These are calculated
from the full group tables in the artifact, not targets. High-cardinality
grouping inflates in-sample association; the team statistic uses side-specific
availability and is not directly comparable to match-level grouping. The
patterns are strongly consistent with competition/team coverage footprints
as well as football history. The CSV cannot identify provider causality.

### Global and fixed-policy metrics

| Model | Features | Accuracy | Balanced acc. | Log loss | Brier | ECE |
|---|---:|---:|---:|---:|---:|---:|
| core | 130 | 0.517146 | 0.435699 | 0.991854 | 0.591740 | 0.017124 |
| compact | 148 | 0.519607 | 0.437235 | 0.988424 | 0.589263 | 0.014421 |
| coverage | 322 | 0.519448 | 0.437117 | 0.988805 | 0.589486 | 0.014485 |

| Model | Selected | Coverage % | Accuracy | Wilson 95% | Mean confidence | H / D / A |
|---|---:|---:|---:|---|---:|---|
| core | 12,401 | 7.303 | 0.801710 | [0.794599, 0.808633] | 0.822333 | 9223 / 0 / 3178 |
| compact | 12,379 | 7.290 | 0.805962 | [0.798901, 0.812833] | 0.824238 | 9243 / 0 / 3136 |
| coverage | 12,362 | 7.280 | 0.806261 | [0.799199, 0.813133] | 0.823608 | 9255 / 0 / 3107 |

COMPACT vs CORE: global accuracy +0.24616 percentage points, log loss
−0.003430, fixed accuracy +0.42522 percentage points. FULL COVERAGE vs CORE:
+0.23026 percentage points, −0.003048, +0.45516 percentage points respectively.
COMPACT vs FULL COVERAGE: +0.01590 percentage points, −0.000382,
−0.02994 percentage points respectively. Nominal Wilson intervals overlap.

### Stability and concentration

| History segment | CORE selected / accuracy | COMPACT selected / accuracy | FULL COVERAGE selected / accuracy |
|---|---|---|---|
| stats_history_available | 4,021 / 0.812484 | 4,865 / 0.800000 | 4,805 / 0.799584 |
| stats_history_unavailable | 8,380 / 0.796539 | 7,514 / 0.809822 | 7,557 / 0.810507 |
| mature_history | 10,688 / 0.809693 | 10,771 / 0.812459 | 10,754 / 0.812163 |
| cold_limited_history | 1,713 / 0.751897 | 1,608 / 0.762438 | 1,608 / 0.766791 |

The available-history segment still loses fixed-policy accuracy relative to
CORE; the unavailable-history segment improves. COMPACT preserves this
redistribution, rather than resolving it. Selection populations differ, so this
is not a causal within-match attribution. COMPACT global accuracy improves in
all four validation quarters, but fixed-policy accuracy falls in Q1 versus CORE
(0.783520 vs 0.786657). Monthly fixed accuracy spans 0.760656–0.849730.

| Model | Tournaments represented | Top1 % | Top5 % | Top10 % |
|---|---:|---:|---:|---:|
| core | 815 | 5.024 | 9.330 | 12.797 |
| compact | 828 | 6.592 | 10.873 | 14.306 |
| coverage | 820 | 6.771 | 11.082 | 14.536 |

Friendlies Clubs (ID 97) is the largest selection group: 816 COMPACT selections
versus 623 CORE and 837 FULL COVERAGE. Concentration rises relative to CORE
but remains slightly below FULL COVERAGE. As an additive selection partition
(no model refit, exclusions or policy changes), COMPACT’s top ten tournaments
contain 1,771 selections at 0.801242 accuracy; its remaining 10,608 selections
have 0.806750 accuracy. For those same remaining tournament IDs, CORE has
10,818 selections at 0.803106 and FULL COVERAGE 10,570 at 0.808231. Thus the
observed COMPACT-vs-CORE gain is not confined to those ten competitions. This
does not prove broad causal or future generalization.

| Month 2024 | COMPACT n | Coverage % | Accuracy | Mean confidence | FULL COVERAGE n | Coverage % | Accuracy | Mean confidence |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2024-01 | 740 | 7.741 | 0.793243 | 0.827961 | 759 | 7.940 | 0.789196 | 0.826953 |
| 2024-02 | 915 | 6.920 | 0.760656 | 0.825003 | 909 | 6.875 | 0.760176 | 0.824366 |
| 2024-03 | 1209 | 6.560 | 0.794872 | 0.820248 | 1203 | 6.527 | 0.801330 | 0.819441 |
| 2024-04 | 1218 | 6.406 | 0.832512 | 0.820598 | 1228 | 6.459 | 0.830619 | 0.818864 |
| 2024-05 | 1116 | 6.933 | 0.824373 | 0.825696 | 1108 | 6.884 | 0.821300 | 0.825182 |
| 2024-06 | 925 | 9.742 | 0.849730 | 0.833809 | 938 | 9.879 | 0.846482 | 0.832829 |
| 2024-07 | 844 | 9.807 | 0.804502 | 0.824347 | 835 | 9.703 | 0.804790 | 0.824729 |
| 2024-08 | 1213 | 7.704 | 0.800495 | 0.821943 | 1204 | 7.646 | 0.800664 | 0.821975 |
| 2024-09 | 1255 | 7.146 | 0.794422 | 0.826135 | 1241 | 7.066 | 0.792909 | 0.826086 |
| 2024-10 | 1197 | 6.872 | 0.794486 | 0.823299 | 1191 | 6.838 | 0.802687 | 0.822479 |
| 2024-11 | 1069 | 6.952 | 0.813845 | 0.824988 | 1075 | 6.991 | 0.813953 | 0.823932 |
| 2024-12 | 678 | 7.301 | 0.803835 | 0.818281 | 671 | 7.226 | 0.801788 | 0.817906 |

### Feature cost and research conclusion

| Model | Features | Fit seconds | Evaluation seconds | Cumulative peak RSS MiB |
|---|---:|---:|---:|---:|
| core | 130 | 52.94 | 3.20 | 7540.91 |
| compact | 148 | 60.72 | 3.39 | 7540.91 |
| coverage | 322 | 360.05 | 3.94 | 8172.82 |

The incremental layer shrinks by 90.625% (192 → 18), total model input by
54.04% (322 → 148), and observed fit time from 360.05 to 60.72 seconds
(5.93× faster). Compact transformation costs 5.52 seconds across both splits;
TRAIN audit costs 52.05 seconds. Dataset storage/loading still includes the
existing counts. RSS includes the audit and prior models, so these values do
not establish isolated inference memory savings.

The next safe step is review of this frozen compact research candidate and its
coverage-segment tradeoffs. There is no automatic promotion, new profile
membership, threshold adjustment, or opening of the locked 2025 period.
