# ML-001 / ML-001A — Global training data readiness

The audit reads the API-Football archive through canonical mappings:

```text
API-Football RawMatchData (immutable audit/source layer)
  -> ExternalMatchId(provider=api_football) -> canonical Match
  -> optional normalized MatchStatistics(provider=api_football)
  -> CORE / STATS / XG eligibility counts
  -> future point-in-time dataset using the existing dataset/feature services
```

**Absence of MatchStatistics != unusable match.** Results, form, goals, Elo and
Poisson can potentially use CORE matches. **xG is an optional enhancement, not
a mandatory global feature.** Counts describe structural eligibility, not a
trained model, adequate history, or proof of point-in-time availability.

## Operator command

From the production repository, with its normal Python environment:

```bash
python manage.py audit_training_readiness
```

Default output includes linked/finished counts, integrity anomalies, CORE/STATS/XG,
raw coverage, normalization statuses/attempts and safe error signatures, UTC
calendar years, static compatibility findings, and at most 20 top tournaments.
There is **no tournament-season matrix, detailed field coverage, distinct-team
union, mapping multiplicity grouping, or history sample in the default run**.

| Section key | Default | Failure policy |
| --- | --- | --- |
| `summary` | Yes: universe, status counts, data anomalies | Essential |
| `tiers` | Yes: CORE, STATS, XG | Essential |
| `raw` | Yes: raw coverage and normalization | Essential |
| `yearly` | Yes: UTC yearly coverage | Essential |
| `compatibility` | Yes: static code review, no DB queries | Essential |
| `competitions` | Yes: top 20 tournaments | Optional on timeout |
| `normalized` | Only `--field-coverage`: all 18 field pairs | Optional on timeout |
| `details` | Only `--details`: distinct identities and mapping multiplicity | Optional on timeout |
| `history` | Only `--history-sample N`, 1..200 | Optional on timeout |

`--by-competition` additionally enables a competition-season breakdown capped
at 100 rows, with `seasons_truncated` indicating omitted rows; it is deliberately
not an unbounded full export. `--top 1..100` controls top tournaments only
(default 20). Canonical IDs are primary; API-Football season identity is the
stored `league_id:season_year` mapping. Missing mappings appear as null.
No dataset, feature builder, provider client or model is invoked.

Human mode flushes progress before every section and named SELECT, then reports
`OK` with elapsed seconds or a safe failure diagnostic. `sections` includes
status, essential flag, elapsed seconds, and per-query names/statuses/timings.
A failing query also has `query_number`, `query_name`, SQLSTATE (if available),
and a whitelisted database exception class. No SQL, DSN, credentials, exception
body or provider JSON is printed. A failure during transaction setup has no
query number (human output uses 0).

`--json` emits one JSON object on stdout, including on essential section failure;
progress is suppressed. A fatal command error is emitted by Django on stderr
with a nonzero exit code. Do not merge stderr into stdout when parsing JSON.

Section statuses are `ok`, `disabled`, `skipped_timeout`, or `failed`. A disabled
or failed section has no data payload: missing data is never represented as zero.
An optional timeout yields overall `status: partial` and exit code 0, preserves
completed core results, rolls back that section and continues. Human diagnostics
spell this `SKIPPED_TIMEOUT`. Essential failures and **all non-timeout DB errors**
are fatal (`status: failed`), with completed sections still reported. Downstream
consumers must inspect section status as well as the command exit code.

For `SKIPPED_TIMEOUT`, use the completed essential counts and compatibility
verdict; treat the skipped detail as unknown. Record its section/query name,
SQLSTATE and elapsed time. Review database load and that query's plan in a
separately authorized DBA session before retrying optional flags. Do not raise
timeouts or infer readiness from missing coverage. Essential failure means the
audit is incomplete and cannot support a global readiness conclusion.

## Scope and denominators

* Universe: canonical matches with at least one API-Football ExternalMatchId.
  `EXISTS` prevents multiple external IDs from multiplying counts. Mapping rows,
  canonical matches with several API IDs, and repeated external-ID groups are
  reported under optional `details`. Duplicate external-ID groups are reported
  as schema-guaranteed zero without a redundant scan. Only `(provider, external_id)` is unique for match links;
  several API fixture IDs can legitimately or incorrectly point at one match.
* Status counts use current canonical status. Finished scored means `finished`
  with both non-null scores; includes AET/PEN normalized to finished. The audit
  does not prove scores are regulation-time scores, which must be resolved for
  future 1X2/goal label definitions. Other statuses retain their own counts.
* CORE additionally requires canonical teams, tournament, season, kickoff,
  different teams, matching season/tournament, and non-negative scores.
  Scores over 20 per side are warnings only and do not exclude CORE. Missing
  relationships/kickoff are normally prevented by current NOT NULL/FK schema.
  The audit does not establish duplicate real-world fixtures under different IDs.
* STATS = CORE plus an API-Football normalized row whose `raw_source` is the
  same match's API-Football STATISTICS row in SUCCESS state. XG = STATS with both
  xG fields non-null. Zero is available, not missing.
* Tier percentages use all finished scored API-linked matches as denominator.
  Raw presence uses all linked matches. Normalization counts/attempts cover
  existing API STATISTICS raw rows only (missing raw is reported separately).
* Normalized field counts/percentages use finished scored linked matches;
  missing/neither includes matches without a normalized row. All-provider-API
  row count and linked row count are also shown. Both/partial/missing partition
  the finished scored denominator for each field. Presence does not require
  SUCCESS; tiers are stricter. Yearly/competition stats and xG likewise measure
  row presence; SUCCESS/EMPTY raw counts are separate.
* Empty denominators yield JSON null percentages, never a misleading 0%.

## Normalization semantics and safe errors

The existing global normalizer increments attempts before processing. Fewer
than two response blocks become EMPTY. SUCCESS follows an upsert of the
normalized row; even all-null fields can be SUCCESS. Exceptions become ERROR
with an exception-class/message string. EMPTY/ERROR need not imply that an older
normalized row is absent. The audit never modifies either layer.

Error aggregation uses SQL CASE with exact whitelisted mapping-error messages,
then a small whitelist of exception classes, otherwise `Other (message suppressed)`.
No arbitrary exception message, raw JSON, token, or provider payload is selected
into Python or printed. Output has at most ten safe signatures.

## Optional history estimate

`--history-sample N`, 1..200, is disabled by default. This intentionally samples
**the latest N finished scored API-linked targets**, ordered by kickoff then ID.
It is a **recency-biased estimate for this sample**, not an unbiased estimate of
archive-wide readiness. Sample count and method are explicit in both formats.

One bounded target-ID query and one query with correlated EXISTS/OFFSET checks
measure whether each side has at least 1, 5, 10, 20 earlier finished scored
canonical matches. Prior matches can come from any provider or competition;
friendlies are included. The predicate is strictly
`previous.start_timestamp < target.start_timestamp`; equal kickoff and target
results do not count. Each threshold checks existence at offset threshold-1,
not an unbounded count or feature calculation. Existing team/kickoff indexes
can support the predicate; the query still has the same PostgreSQL timeout.
This estimates history quantity, not actual feature availability and does not
reproduce TeamFeatureBuilder's friendly exclusion or missing-score semantics.

## Reviewed pipeline compatibility — NOT_READY

The structured `compatibility` section is a versioned **static review**, not
runtime introspection or an automatic proof; re-review after pipeline changes.
The archive may have substantial CORE readiness while the current global
API-Football DatasetBuilder path remains NOT_READY.

| Status | Finding and code evidence |
| --- | --- |
| BLOCKER | `DatasetBuilder.build`, `_build_elo_tracker`, `_build_row` in `predictions/services/dataset.py` use SofaScore tournament/season lookups and season metadata. Canonical-only API-Football entities cannot be addressed through current arguments. |
| BLOCKER | `TeamFeatureBuilder._get_match_statistics` in `football/services/features.py` parses SofaScore `statistics -> ALL -> groups -> statisticsItems`. It ignores normalized MatchStatistics; API-Football `response` blocks yield missing statistics features. |
| BLOCKER | `_get_matches` prefetches statistics without provider; `_get_match_statistics` takes the first unordered raw row. Fallback `.get()` can raise MultipleObjectsReturned. No explicit provider selection or safe fallback policy exists. |
| BLOCKER | `PoissonPredictor._league_history` in `football/services/poisson.py` also uses SofaScore tournament identity and materializes history per prediction. |
| PASS | `MatchFeatureBuilder._build_team` passes target kickoff; `TeamFeatureBuilder._get_matches` uses `start_timestamp__lt` and finished status. Form, goals, statistics and derived windows are drawn from prior matches only. |
| PASS | Dataset `_build_row` exports current scores as target labels after feature calculation. `build` reads Elo features before `finally: elo.update(match)`, even for skipped/failed rows. |
| PASS | Poisson `_league_history` uses strictly earlier finished scored matches for league and venue goal features, without current target scores. |
| WARNING | EloTracker has no timestamp guard. Sequential equal-kickoff rows sharing a team can consume a tied row's result. Dataset loop also omits intervening non-target fixtures from updates after initial history. |
| WARNING | Earlier kickoff alone does not establish earlier completion or historical statistics availability. Corrected/backfilled data have no as-of version cutoff in these builders. |
| WARNING | TeamFeatureBuilder history crosses providers/tournaments, excludes names containing `friendly`, and does not filter out null scores. |
| WARNING | `evaluate_baseline_1x2.py` uses chronological row folds and explicit feature columns, but timestamp ties may straddle folds. `evaluate_out_of_time_1x2.py` sorts supplied files without asserting disjoint matches or `train.max < test.min`. `evaluate_markets.py` still uses SofaScore selection. |

Canonical aliases available from the existing global normalizer:
`expected_goals -> xg`, `total_shots -> shots`,
`shots_on_target -> shots_on_goal`, `accurate_passes -> passes_accurate`.
`passes_pct` is percentage units; the existing derived pass accuracy is a ratio.
Possession, corners, shots inside/outside box, fouls, cards and offsides have
canonical counterparts, but the current raw reader cannot consume them.

API-Football normalization does not supply the SofaScore-specific big-chance
family, touches in opponent box, final-third entries, through balls, recoveries,
interceptions, tackles or clearances used by Team/MatchFeatureBuilder. The
exported DatasetBuilder subset includes big chances and pass accuracy; API-only
raw parsing degrades even otherwise supported xG/shots/corners/possession.
ML-001 changes none of these methodologies, fields, labels or provider policies.

## Production safety and limitations

All database work is SELECT aggregation or bounded scalar projection. Existing
unique constraints make the provider-filtered raw/statistics joins one-to-one;
there is no full Match/raw-payload materialization or N+1 competition lookup.
PostgreSQL sections run in short `SET TRANSACTION READ ONLY` transactions with
15-second statement and 1-second lock-wait timeouts. An application guard stops
new queries after 120 seconds (an in-flight statement can add up to 15 seconds).
No explicit/table-write locks, writes, migrations, indexes or schema changes
are issued. Normal SELECT access locks still exist under PostgreSQL MVCC.
Separate sections can observe concurrent backfill changes; small differences
between sections are possible and explicitly reported. SQLite test runs use
the same SELECT logic without PostgreSQL-only SET commands.

The operator's ML-001 PostgreSQL dry run (~1.09M linked matches) exceeded the
safe budget, but the old command did not identify the failing query. ML-001A
cannot retrospectively attribute that failure. Production PostgreSQL was not
accessed during hardening; performance at that scale remains to be measured.

Timeouts remain **15 seconds per statement, 1 second for locks, 120 seconds
before starting another SELECT**; an in-flight statement may add up to 15 seconds.
SQLSTATE `57014` is classified as `timeout` (PostgreSQL also uses this for other
query cancellations), `55P03` as `lock_timeout` (also lock-not-available), and the
application guard as `total_budget`. Other database errors are never skipped.
Each section owns a separate transaction, with `SET LOCAL` settings discarded
on commit/rollback, including failed optional sections. Existing PostgreSQL
atomic blocks and manually disabled autocommit are rejected before queries: otherwise local settings/locks could
survive until the caller's outer commit. There is no audit-wide transaction or
global/session timeout mutation. SELECT takes ordinary access-share locks; it
does not take row-write locks or block ordinary collector DML, though DDL and
I/O contention remain possible. SQLite tests mock PostgreSQL timeout behavior.

### Query review and production scale philosophy

Every ORM query in `predictions/services/readiness.py` was inspected. Query names
below are emitted before execution and recorded with timings; they identify the
exact aggregate that exhausted a budget without exposing its SQL.

| Section / queries | Review and changes |
| --- | --- |
| `summary`: `status_counts`, `universe_and_anomalies` | Two scans; universe/finished totals and all integrity counters share one conditional aggregate. Removed separate totals scan. Status projection is grouped, not a match-row materialization. |
| `tiers`: `core_stats_xg` | One conditional aggregate for all tiers; reuses summary denominator. Provider-filtered raw/stat joins have at most one row per match by existing `(match, provider, data_type)` / `(match, provider)` uniqueness. No `DISTINCT` or external-ID join multiplication. |
| `raw`: `raw_type_counts`, `normalization_status_and_attempts`, `safe_error_signatures` | Provider-scoped raw rows use a direct external-match-ID semijoin, avoiding a nested Match universe scan. Removed `COUNT(DISTINCT match_id)` because each data type is unique per provider/match. Statuses and attempts now share one aggregate. Error signatures are whitelisted SQL CASE, capped at ten; JSON is never inspected. |
| `yearly`: `yearly_coverage` | One grouped query, bounded by PostgreSQL calendar-year domain, ordered by UTC year. Same unique joins; no Python match materialization. |
| `competitions`: `top_tournaments`, optional `competition_seasons`, `tournament_mappings`, `season_mappings` | Top 20 (configurable to 100); matrix not queried by default. Optional matrix reads 101 aggregate rows to detect truncation, returns 100. Mapping projections are restricted to those IDs. Empty ID lists do not issue SQL. LIMIT bounds output/sort result, **not the input scan/grouping cost**, so this section may time out and is optional. |
| `normalized`: `all_field_pairs`, `provider_rows`, `linked_rows` | ML-001 already used one aggregate for all 54 home/away/both counters, not 54 scans. Retained it behind `--field-coverage`, removed denominator recount and repeated universe subquery (scored filtering now uses the match FK); two ancillary row-count queries remain optional. No JSON inspection. |
| `details`: `scored_details`, `distinct_teams`, `mapping_rows`, `mapping_multiplicity` | Existing single-table DISTINCT aggregates, home/away UNION and mapping HAVING grouping moved out of default. The unique external-ID duplicate scan is removed. These queries can scan many rows and are optional. |
| `history`: `sample_targets`, `prior_history_thresholds` | At most 200 target IDs and bounded scalar results. Eight correlated EXISTS/OFFSET probes per sampled target only. No global self-join. Disabled method is not called by run(). |

Provider-scoped base querysets explicitly clear ordering. The canonical universe
retains `EXISTS` on ExternalMatchId to avoid counting multiple API IDs twice;
PostgreSQL may implement this as a semijoin, but no claim about its actual plan
is made without EXPLAIN. Raw/stat base querysets use provider-scoped ID
subqueries without redundant DISTINCT. Default denominators are cached from
summary, with possible concurrent-backfill drift documented above. The populated
SQLite fixture now executes nine SELECTs by default; optional field coverage
executes three, independent of field count. No unbounded match/raw queryset is
converted to Python objects.

No new index is asserted necessary without production query-plan evidence.
**RECOMMENDED INDEX FOR FUTURE REVIEW (conditional, not created):**
`football_externalmatchid(provider, match_id)` if the universe/semijoin probes
are the bottleneck. Existing indexes cover `(provider, external_id)` and the
single-column match FK, but not this provider/match pair. A composite index
could support provider-scoped ID projection and existence probes with fewer
heap reads. Review actual plans, selectivity, storage and collector write cost
before separately authorizing it. Existing raw/stat unique indexes already
support the filtered joins; no additional raw/stat index is recommended here.

## Isolated verification

Tests live in `tests/safe/test_training_readiness.py` and use
`config.settings_test`, SQLite in memory. Because those settings import base
settings which call dotenv, use this exact isolated runner to avoid even reading
`.env`:

```bash
.venv/bin/python - <<'PY'
import os
from unittest.mock import patch
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings_test'
with patch('dotenv.load_dotenv', return_value=False):
    import django
    django.setup()
from django.core.management import call_command
call_command('test', 'tests.safe.test_training_readiness', 'tests.safe.test_environment', verbosity=1)
PY
```

Before ML-002, obtain actual production counts/denominators, chronological and
competition coverage, normalization errors and integrity/mapping anomalies,
CORE/STATS/XG proportions and section timings. Decide if a bounded history
sample is needed, confirm labels/availability requirements, and explicitly
approve the scope of adapting existing builders to canonical identities and
provider-selected normalized history. ML-001 neither starts ML-002 nor claims
that source-code findings measure current production archive coverage.
