# ML-002: Global API-Football Point-in-Time Dataset V1

`global_api_football_v1` is the canonical API-Football production research
schema: 12 metadata columns, 538 feature columns and 15 target columns (565 total).
`predictions.services.global_dataset.GlobalDatasetBuilder` constructs datasets;
`football.services.point_in_time` owns bounded canonical feature primitives.
There is no new prediction engine, training pipeline, collector or DB model.

## Legacy boundary and performance inspection

`predictions.services.dataset.DatasetBuilder` and `build_dataset` remain unchanged:
they are the SofaScore-era research dataset path, with SofaScore tournament and
season lookup, raw statistics parsing, and minimum-history filtering.
`MatchFeatureBuilder` invokes `TeamFeatureBuilder` for two teams. Each team reads
three scopes (overall/home/away), each with one history query and one raw-data
prefetch: **12 history/raw queries per target**, plus initial target/Elo queries.
Legacy also materializes all target matches and output rows. Global V1 does not
invoke either builder.

Global reads scalar canonical fields in `(start_timestamp, pk)` keyset pages
(default 500, configurable 1–5000). Each page has one match SELECT and one
`MatchStatistics(provider=api_football)` SELECT; there may be one final empty
match SELECT. No OFFSET, per-target history queries, raw JSON, or accumulated
output rows. Fixture metadata uses a scalar correlated subquery; multiple
API-Football aliases cannot multiply targets. The earliest mapping PK is the
stable selected alias. Existing match kickoff, mapping match-FK and normalized
statistics indexes are used; production planner/runtime has not been measured.

State is O(canonical teams × 60 observations + batch size), not O(matches).
Each team has three deques of maxlen 20, a lifetime count, and Elo scalar state.
Equal-kickoff pending results also use bounded deques and aggregated counts/Elo
deltas; no unbounded timestamp-group list is necessary. Stored numeric
observations are shared between the overall and venue deque. CSV is streamed.

## Universe and temporal semantics

Targets require an API-Football `ExternalMatchId`, finished status, both scores,
distinct valid canonical teams, valid tournament/season and aware kickoff.
Following ML-001 CORE validity, scores must be nonnegative and the season must
belong to the match tournament. SofaScore IDs are never required or exported.

History is **all valid canonical CORE matches across competitions and providers**,
matching canonical team-history ownership; API-Football linkage restricts targets,
not canonical prior results. Provider-specific statistics are always API-Football
only, with no fallback. The target date/tournament/season filters do not restrict
history. There is no name-based friendly exclusion in Global V1. Canonical team
boundaries are preserved: no merging clubs, women, youth or reserve identities.

Every feature uses only prior matches with kickoff strictly less than the target
kickoff. Features accept team IDs and kickoff, never a target Match/score/stats
object. Labels are computed separately. Results and normalized stats are staged
after row emission and committed only when the timestamp advances. This holds
across SQL page boundaries. Equal-time games cannot inform each other's features.
Rows are ordered by UTC kickoff then canonical ID, with one row per match.

Elo reuses `EloTracker` defaults and expected-score calculation: initial 1500,
K=20, home advantage=80, logistic divisor=400, no decay/reset. For a single game,
updates match the existing tracker. Within an equal-time group, all changes use
pre-group ratings and are summed per team, including anomalous shared-team games.
This explicitly extends pre-match semantics without ordering those games as history.

This is **kickoff-based historical point-in-time**, not an ingestion-time snapshot:
it cannot reconstruct when a correction or normalized statistic became available.
As required by V1, an earlier kickoff is the cutoff; actual final-whistle and
provider publication timestamps are not modeled. Exports use separate read-only
SELECT batches, not a long database snapshot. Concurrent score/kickoff/mapping
changes can affect reproducibility; use stable source data for reproducible runs.

## Features and missingness

For each side, `prior_matches` counts all earlier valid canonical games;
`days_since_previous_match` is elapsed seconds / 86400 (null on cold start).
`home/away_overall_last_{5,10,20}_*` uses the last N games; corresponding `venue`
columns use the home team's earlier HOME games / away team's earlier AWAY games.
Equal-time prior games are ordered by canonical ID within each rolling window.

Each window includes matches, points per match, win/draw/loss rates, goals for,
against and difference averages, clean-sheet and failed-to-score rates.
All averages/rates are null for empty windows; count is zero. Fewer than five
prior matches never excludes a row. Report cold start means either team has <5
prior games (not only zero games).

All 16 requested normalized statistics plus xG have `_avg` and `_count` columns
for every side/scope/window. Windows contain the last N matches, not the last N
non-null statistics. Null/non-finite values do not contribute; real zeros do.
Counts measure non-null observations per individual metric and permit coverage
calculation as count / window matches. Percentages retain normalized model units
(0–100), not fractions. No imputation or target-match enrichment is performed.
Rows-with-stats/xG report counts mean any available corresponding history in any
exported overall/venue window on either side. Stats excludes xG for this counter.

Targets include scores, total/difference, H/D/A, three result indicators, BTTS,
over 1.5/2.5/3.5 and each team's over 0.5/1.5 indicators. No odds, injuries,
provider predictions, lineups, players, or prospective snapshots are included.

## Export and operator contract

```bash
.venv/bin/python manage.py build_global_dataset --from 2024-01-01 --to 2024-12-31 --output datasets/global_2024.csv
```

Both inclusive UTC dates, a positive `--limit`, or explicit `--all` are required.
One date alone requires `--limit` or `--all`. `--all` prints a long-run warning.
Optional `--tournament` and `--season` are canonical PKs; neither is required.
`--limit` bounds emitted rows, **not historical warm-up**. Even a 100-row smoke in
2026 must scan earlier canonical history to build valid global Elo. Progress is
printed every 10,000 processed games, including warm-up (`--progress-every`).
A recent bounded date range alone also requires this historical scan.

Output must resolve inside repository `datasets/` and have `.csv` extension.
Existing output/report files are never overwritten. Null is an empty CSV cell.
An empty dataset still produces a header and report. On failure an incomplete CSV
may remain; a run is complete only after its `.report.json` sidecar exists with
`complete: true`. Choose a new filename for retries. Generated datasets are ignored
by Git (previously tracked legacy CSV files are unaffected).

The sidecar records schema/provider/generated_at, requested and actual dates,
filters, counts, elapsed time and separate ordered metadata/feature/target column
lists. **Model pipelines must select `feature_columns`, not every non-target CSV
column.** Column order/names are frozen by a golden SHA-256 test; changes require
a new schema identity. Parquet is deferred: no pyarrow/fastparquet dependency is
currently declared, and V1 adds no dependency.

## Validation and known operational issue

Safe tests: `config.settings_test`, in-memory SQLite, synthetic fixtures, no
provider calls. Coverage includes canonical identity, chronology, equal kickoff
across batches, Elo, windows/venues, provider isolation, target-score/stat mutation,
missing enrichment, cold starts, targets, CSV/schema, SQL count, output safeguards
and bounded equal-time state. Production PostgreSQL is not exercised by Codex.

Non-blocking ML-001 issue retained unchanged: **yearly grouping exceeded the 15s
safety budget on approximately 1.09M matches**. The static ML-001 compatibility
report still describes the unchanged legacy `DatasetBuilder` as NOT_READY; it is
not an assessment of this explicitly versioned global path.
