# ML-001 — Global training data readiness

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

Default output includes overall status/integrity, raw coverage, normalization,
all 18 paired normalized fields, tiers, UTC calendar years, top 10 competitions
and top 10 competition-season combinations, static compatibility findings and
section elapsed times. `--json` emits the same report as valid JSON on stdout.
`--by-competition` expands the competition-season list to at most 100 combinations;
`seasons_truncated` explicitly reports omitted combinations. `--top 1..100`
controls the tournament list and the default combination limit. Canonical IDs
are primary; API-Football season identity is the stored `league_id:season_year`
external mapping, not a SofaScore ID. Missing external mappings appear as null.
No full dataset, feature builder, provider client or model is invoked.

## Scope and denominators

* Universe: canonical matches with at least one API-Football ExternalMatchId.
  `EXISTS` prevents multiple external IDs from multiplying counts. Mapping rows,
  canonical matches with several API IDs, and repeated external-ID groups are
  reported separately. Only `(provider, external_id)` is unique for match links;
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

Production query plans and runtime have **not** been measured. Even aggregate
scans can consume I/O; a timeout deliberately fails the command with no partial
success report and a sanitized error. Do not blindly raise budgets or create
indexes. Review load/query plans separately if the operator run cannot finish.
The default does not run the optional history query. No production `.env` or
PostgreSQL was accessed during implementation.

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
