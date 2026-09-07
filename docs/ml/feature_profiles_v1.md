# ML-003A — Feature Registry & Model Feature Profiles

Dataset: `global_api_football_v1` (ML-002). Registry:
`global_api_football_feature_registry_v1` in
`predictions/services/feature_registry.py`. Default profile: `core_v1`.
No training, model artifacts, encoding or calculation changes are part of ML-003A.

## Column contract

The registry covers all 565 exporter columns: 11 metadata, 538 features,
16 targets. Each immutable `ColumnSpec` declares `name`, `role`, `group`,
`source`, `optionality`, and `layer`. Roles are disjoint. Dataset column order
is preserved in every profile, returned as an immutable tuple.

Generation uses explicit V1 metric declarations, home/away, overall/venue,
and windows 5/10/20. There is no substring-based classification. Every generated
entry is checked against the real ML-002 `COLUMNS`; a frozen SHA-256 contract
also rejects changes to names/order. Metadata and targets reuse the exporter's
actual declarations. Changing the schema requires explicit registry review;
future changes to feature selection must use a new profile version.

`optionality` describes values, never permission to omit required columns:

- `always`: counts (including zero), Elo (including initial rating), metadata,
  and targets are emitted by ML-002.
- `nullable_without_history`: CORE rolling rates/averages and rest days are
  null when the corresponding prior history is absent.
- `nullable_without_observations`: statistics/xG averages are null without
  observed values. Their counts remain zero, including for partial coverage.

Sources are `canonical_match` (including canonical external fixture mapping),
`rolling_results`, `rolling_api_football_statistics`, `elo`, and `derived`
(score-derived targets). The independent `layer` field assigns coverage counts
to CORE, statistics or xG without confusing those layers with the `coverage` group.

All 11 metadata columns are excluded from profiles: `match_id`,
`api_football_fixture_id`, `start_timestamp`, `tournament_id`, `tournament_name`,
`season_id`, `season_name`, `home_team_id`, `away_team_id`, `home_team`, `away_team`.
Never select model inputs merely by numeric dtype: raw IDs are not model features.

All 16 targets are explicitly registered through the frozen exporter contract:
`target_home_goals`, `target_away_goals`, `target_total_goals`,
`target_goal_difference`, `target_result`, `target_home_win`, `target_draw`,
`target_away_win`, `target_btts`, `target_over_1_5`, `target_over_2_5`,
`target_over_3_5`, `target_home_over_0_5`, `target_home_over_1_5`,
`target_away_over_0_5`, `target_away_over_1_5`.
`validate_feature_columns` hard-rejects targets, metadata, unknowns and duplicates;
profile lookup and schema validation also enforce this guard.

## Controlled profiles

| Profile | Features | CORE | STATS including counts | XG including counts |
| --- | ---: | ---: | ---: | ---: |
| `core_v1` | 130 | 130 | 0 | 0 |
| `core_stats_v1` | 514 | 130 | 384 | 0 |
| `core_stats_xg_v1` | 538 | 130 | 384 | 24 |
| `full_research_v1` | 538 | 130 | 384 | 24 |

CORE retains all ten result-history metrics in each of the twelve
side/scope/window combinations: matches, points per match, win/draw/loss rates,
goals for/against and difference averages, clean-sheet and failed-to-score rates.
Four prior-match/rest columns and six Elo columns complete the 130-column baseline.
This is the compact result-only subset of the existing schema; it introduces no
new features. Venue rates/averages use `core_venue`; overall rates use `core_form`
or `core_goals`. All match counts use `coverage`.

CORE group counts: `core_form` 24, `core_goals` 30, `core_venue` 54,
`core_elo` 4, `core_rest/history` 2, `coverage` 16.
STATS adds 192 averages and 192 counts. XG adds 12 averages and 12 counts.
Command layer totals include counts, while group totals put counts in `coverage`.

STATS includes normalized API-Football shots, shots on/off goal, blocked shots,
shots inside/outside box, possession, corners, offsides, fouls, yellow/red cards,
goalkeeper saves, passes, accurate passes and pass percentage. CORE contains
none of these and no xG. `full_research_v1` is an explicit research alias of the
complete feature set, never the default model profile.

## API and header inspection

```python
from predictions.services.feature_registry import (
    get_feature_profile, get_metadata_columns, get_target_columns,
    describe_profile, validate_dataset_schema, validate_csv_header,
)

features = get_feature_profile("core_v1")
report = describe_profile("core_v1")
validate_csv_header("datasets/ml002_smoke_2019_10.csv", "core_v1", strict=True)
```

```bash
python manage.py inspect_feature_profile core_v1
python manage.py inspect_feature_profile core_v1 --json
python manage.py inspect_feature_profile core_v1 --csv-header datasets/ml002_smoke_2019_10.csv --strict
```

The command reads only the CSV header, with no database/provider queries and no
row materialization. It can also run with `--settings=config.settings_test`.
Failures raise `CommandError` (nonzero CLI exit). `--json` produces a single JSON
object on success, including ordered features and optional schema validation.

Both validation modes reject duplicates, unknown columns, missing metadata,
missing targets, and missing selected features. Non-strict mode permits known
subsets and reordering. Strict mode requires all 565 columns in exact ML-002 order.
Header validation does not certify row values, temporal correctness or archive
completeness. Null handling/imputation belongs to a later training protocol;
counts must stay alongside optional averages and null must not silently mean zero.

## Experiment principle

Compare MODEL A (CORE), MODEL B (CORE + STATS), and MODEL C
(CORE + STATS + XG). Use identical eligible matches, temporal splits, targets,
training/evaluation methodology and metrics so differences can be attributed to
the added information layer. Report coverage and cold-start strata as well as
aggregate results. Do not compare a selectively enriched cohort against a different
CORE cohort and attribute that difference solely to features.

The supplied readiness snapshot has approximately 1,031,688 CORE, 673,811 STATS
and 33,424 XG records: stats coverage is about 65%, and xG coverage about 3.2%.
These are archive readiness proportions, not guaranteed per-row historical
feature coverage. Stats missingness/count indicators are mandatory; xG is optional
and is not a required global information layer. The supplied ML-002 October smoke
has 30 rows with stats history and no rows with xG history out of 100 rows.

No team/tournament/season target encoding, result-derived feature encoding,
future aggregates, or categorical ID features are introduced. Future categorical
experiments require a separate task with temporal safeguards. Pre-match inputs
remain strictly before kickoff; targets and point-in-time calculations are unchanged.

## Archive completeness

Historical backfill is still progressing backwards from 2019-08 towards 2008.
Early-history ML-002 rows therefore are not yet finally reproducible: further
backfill can change their available prior history. Build the final master dataset
after sufficient history coverage, or pin an explicit archive cutoff/version
identifying a stable source snapshot. This does not block registry or evaluation
protocol development. ML-003B training is a separate task and is not started here.
