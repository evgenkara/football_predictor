# Round in 60 Data Readiness

## Executive decision

**FC-007B.3B update — the canonical round-number foundation is implemented.**

`football.Match.round_number` now provides nullable, provider-neutral ordinary
round identity, backed by a `(tournament, season, round_number)` index. Canonical
rows populated by supported normalization can deterministically answer “Which
matches belong to tournament X, season Y, round Z?” without querying provider JSON.
Historical rows were not backfilled by FC-007B.3B and therefore remain null unless
they are collected or updated through a supported normalization path later.

A result-only Round in 60 V1 can now proceed to the separately reviewed round
completeness and facts service. V1 can be restricted to an explicit allowlist of
canonical `Tournament.id` values known by configuration to be ordinary domestic
leagues. That is an auditable restriction, but it is not a claim that the current
`Tournament` schema classifies competitions.

“Table Impact” is not feasible now. There is no canonical standings model, snapshot,
or standings service. It must be omitted from the first result-only V1 and designed as
a separate football-domain foundation before either Table Impact or League Pulse
claims table movement.

## Evidence and boundaries

This audit used repository models, migrations, services, normalizers, and tests only.
It did not query PostgreSQL, read production `RawMatchData`, call a provider, or make
another network request.

Relevant evidence:

- `football/models.py` defines the canonical entities and match indexes.
- `football/migrations/0008_match_round_number_and_more.py` adds only the nullable
  canonical round field and its authorized composite index. There is still no
  competition-type or standings schema.
- `football/application/matches.py` owns public status normalization and deterministic
  kickoff ordering.
- `football/services/collector.py`, `football/services/history.py`, and
  `football/services/tournament_history.py` persist SofaScore event status, current
  scores, and full event/tournament/season JSON. No repository fixture proves a
  stable, unambiguous SofaScore ordinary-round source, so these paths leave the
  canonical field null.
- `data_collector/api_football/global_collector.py` maps API-Football statuses and
  persists canonical scores. It now strictly normalizes supported API-Football
  `league.round` labels into `Match.round_number` on create and refresh.
- `predictions/models.py` and `predictions/services/snapshots.py` define immutable,
  provider-neutral probability snapshots and the mutable official-publication
  pointer.
- `content_engine/models.py`, `content_engine/migrations/0003_contentmatchprovenance.py`,
  and `content_engine/services/provenance.py` define ordered multi-match provenance.
- `tests/api/test_matches.py`, `tests/safe/test_prediction_snapshots.py`,
  `tests/safe/test_content_formats.py`, and
  `tests/safe/test_content_multi_match.py` exercise canonical status, scores,
  pre-match probabilities, and provenance. `tests/safe/test_round_number.py` and
  `data_collector/tests/test_api_football_rounds.py` establish the canonical round
  contract, model/index behavior, and offline API-Football create/refresh behavior.

## Current canonical data map

| Model | Field | Type | Population source | Semantics | Nullable / blank | Index evidence |
| --- | --- | --- | --- | --- | --- | --- |
| `Match` | `id` | `BigAutoField` | Database | Canonical match identity | No | Primary key |
| `Match` | `tournament` | `ForeignKey(Tournament, PROTECT)` | Provider identity normalized to a canonical relation | Canonical | No | Automatic FK index; also leads `(tournament, season, start_timestamp)` |
| `Match` | `season` | `ForeignKey(Season, PROTECT)` | Provider season normalized to a canonical relation | Canonical | No | Automatic FK index; also in `(tournament, season, start_timestamp)` |
| `Match` | `home_team`, `away_team` | `ForeignKey(Team, PROTECT)` | Provider teams normalized to canonical relations | Canonical | No | Automatic FK indexes plus side/kickoff composite indexes |
| `Match` | `start_timestamp` | `DateTimeField` | API-Football `fixture.date`; SofaScore `startTimestamp` | Canonical kickoff; collectors parse/store aware time | No | Field index plus three composite indexes |
| `Match` | `status` | `CharField(max_length=50)` | API-Football status short code mapped by `STATUS_MAP`; SofaScore `event.status.type` stored directly | Mixed historical aliases, normalized on read by `normalize_public_status` | Database non-null; empty string allowed | No status index |
| `Match` | `home_score`, `away_score` | `IntegerField` | API-Football `goals.home/away`; SofaScore `homeScore.current/awayScore.current` | Canonical score columns | Yes | None |
| `Match` | `round_number` | `PositiveIntegerField` | Strict normalization of proven provider input; currently API-Football `league.round` | Ordinary numeric competition matchday/round only | Yes; null means unavailable, ambiguous, or unsupported | Composite `(tournament, season, round_number)` |
| `Match` | `raw_data` | `JSONField` | Provider event/fixture copy | Provider-specific audit/convenience JSON, not a canonical field contract | Empty object allowed | None |
| `Tournament` | `name`, `slug`, `country_code` | Text fields | Provider tournament/league data | Canonical presentation identity; no format/type semantics | Text may be blank except model validation for `name` | No type index because no type field exists |
| `Season` | `name`, `tournament` | Text plus FK | Provider season data | Canonical season identity | Relation non-null | Automatic tournament FK index |
| `ContentMatchProvenance` | `position`, `match`, `prediction_snapshot` | Positive integer plus FKs | Content generation service | Canonical ordered source set; snapshot optional | Snapshot yes; other fields no | FK indexes and uniqueness on item/position and item/match |

### Round / matchday representation

`Match.round_number` is the canonical representation of an ordinary numeric
matchday/round. It intentionally does not represent a stage, phase, group, playoff,
week, provider enum, or provider identity. Unsupported or ambiguous values remain
null.

`ApiFootballHistoricalCursor.phase` in `data_collector/models.py` means collector
workflow state (`discovery`, `details`, `complete`). It is unrelated to a football
competition phase and must never be used as one.

The JSON fields on `Match`, `Tournament`, and `Season` remain provider-specific and
are not query contracts. Deterministic API-Football test fixtures establish only
`Regular Season - N` and `Round N` as supported full-label shapes. No universal raw
round shape is assumed.

## Primary query answer

For rows with a non-null canonical round number, persisted data can answer the
tournament, season, and round parts and classify completed candidates by normalized
status plus score presence. Null rows remain ineligible; date gaps and inferred team
participation must never substitute for missing round identity.

Therefore the schema can now deterministically select the persisted members of
league X, season Y, round Z. A separate completeness service is still required to
validate whether that persisted member set is suitable for facts-only generation.

## Competition type support

The persisted canonical schema cannot reliably distinguish:

- domestic league;
- cup;
- group stage;
- knockout;
- playoff; or
- friendly.

`Tournament` contains identity and presentation fields only. Names and slugs are not
a safe type system, while provider JSON may differ by source and is not normalized.
The `Match` schema also has no stage or phase discriminator.

For the smallest honest V1, the caller should provide an explicit allowlist of
canonical tournament IDs whose competition format has been reviewed as a normal
domestic league. This follows the existing content convention of configuration keyed
by canonical tournament IDs and does not expose provider IDs. Automatic global
competition discovery remains unavailable. Split-stage leagues and playoffs must be
excluded unless a later canonical competition-format design supports them.

## Completed match contract

The repository-wide public status boundary is
`football.application.matches.normalize_public_status`. It recognizes these
finished aliases case-insensitively after trimming:

```text
finished, ft, aet, pen, afterextra, afterpenalties
```

API-Football normalization maps `FT`, `AET`, and `PEN` to stored `finished`.
SofaScore collectors store `event.status.type`; the public normalizer handles known
historical values. Postponed, cancelled, interrupted, suspended, abandoned, awarded,
and walkover states normalize separately and are not finished.

The safest future result eligibility predicate using current data is:

```text
normalize_public_status(match.status) == "finished"
and match.home_score is not None
and match.away_score is not None
```

Round membership, required once the schema gap is filled, and the configured
ordinary-league allowlist are additional eligibility requirements. A past kickoff or
non-null score by itself must never establish completion.

There are no separate canonical normal-time, extra-time, or penalty-shootout score
fields, and no canonical shootout winner field. Although `AET`/`PEN` can normalize to
finished, API-Football mapping collapses that status distinction to `finished`.
Ordinary league-only V1 avoids presenting knockout-specific score meaning. Awarded,
walkover, abandoned, cancelled, and postponed fixtures must not be rendered as
ordinary final-score cards.

## Score contract

Final card scores live directly on `football.Match.home_score` and
`football.Match.away_score`. API-Football writes `goals.home` and `goals.away` to
those fields on create and refresh. SofaScore collectors write
`homeScore.current` and `awayScore.current`.

The columns are nullable because scheduled, postponed, and partially collected
matches may not have scores. Combined with the finished-status predicate, they are
safe for a canonical result recap without reading `RawMatchData`. The schema does
not identify the score period or preserve a shootout breakdown, so V1 must not claim
penalty or extra-time details.

## Minimum match completeness

| Required fact | Current storage | Schema guarantee | Semantic readiness |
| --- | --- | --- | --- |
| Canonical Match ID | `Match.id` | Required | GREEN |
| Tournament | `Match.tournament` | Required FK | GREEN |
| Season | `Match.season` | Required FK | GREEN, though no constraint proves `match.tournament == season.tournament` |
| Round | Missing | None | RED |
| Kickoff | `Match.start_timestamp` | Required, indexed | GREEN |
| Home team | `Match.home_team` | Required FK | GREEN |
| Away team | `Match.away_team` | Required FK | GREEN |
| Finished state | `Match.status` plus read normalization | Non-null but blank and unknown values are possible | YELLOW |
| Final home/away score | `Match.home_score`, `Match.away_score` | Nullable | YELLOW; require both values |

Names are presentation facts but may be empty at the database level in provider
normalization paths. A future builder should validate non-empty display names even
though canonical relationships themselves are required.

## Preferred bounded ORM query design

The canonical selection service should query **all** round members, not only
finished matches, so it can determine the denominator and detect partial or
postponed rounds:

```python
Match.objects.filter(
    tournament_id=tournament_id,
    season_id=season_id,
    round_number=round_number,
).select_related(
    "home_team",
    "away_team",
    "tournament",
    "season",
).order_by("start_timestamp", "id")
```

The application service should classify the bounded result in Python with the shared
public status normalizer. This avoids duplicating aliases and retains unfinished
members for closure checks. It is one SQL query with no per-match relationship
queries. If an optional upset feature is requested, one additional bulk
`PredictionPublication`/`PredictionSnapshot` query is expected; no single-match
lookup loop is acceptable.

The implemented `(tournament, season, round_number)` composite index supports this
lookup. A status index is not necessary for the intended small per-round result set
unless query-plan evidence later establishes otherwise. Scores do not need indexes
for this query.

## Round closure and postponed matches

V1 should use an explicit, deterministic closure policy rather than an estimated
match count or elapsed-time guess.

For every canonical member of the round:

- include it as a result card only when status normalizes to `finished` and both
  scores are present;
- treat `postponed`, `cancelled`, `abandoned`, `awarded`, and `walkover` as explicit
  excused omissions and count each by status;
- block publication for `scheduled`, `live`, `interrupted`, `suspended`, or `unknown`;
- block publication for a finished row missing either score; and
- require at least one eligible finished result.

Thus a 10-match round with nine scored finished matches and one currently postponed
match is publishable as a nine-card recap. It must state **“9 of 10 matches
completed; 1 postponed”** (or an equivalent exact factual line). The postponed match
must not receive a result card.

The V1 content key represents one logical round recap. Once content is generated,
especially once provenance is lifecycle-locked, a later rescheduled result must not
mutate it and must not automatically create a second item under a new key. A future
editorially approved revised format must use an explicit new semantic version/key;
silent regeneration would rewrite the historical story.

This policy depends on the provider continuing to retain the match's normalized
round membership when its kickoff changes. The API-Football refresh path recomputes
the same safe canonical round from the fixture label independently of kickoff, and a
deterministic regression test covers a changed kickoff.

## Partial rounds

Choose **A: require the complete round**, where “complete” means every persisted
round member is either an eligible scored finished match or one of the explicit
excused omission statuses above.

Do not use a percentage threshold and do not use a deadline in V1. For eight finished
matches and two scheduled tomorrow, Round in 60 waits. A threshold could publish
while known fixtures remain to be played; a deadline would additionally need a
durable original schedule and timezone/product policy that the current schema does
not provide.

## Stable round identity and content key

Canonical `Tournament.id`, `Season.id`, and `Match.round_number` are now available.
The exact V1 key should be:

```text
round-in-60:t<tournament-id>:s<season-id>:r<round-number>:v1
```

Example:

```text
round-in-60:t12:s48:r7:v1
```

All components are canonical values. The key contains no provider ID, provider
round label, date guess, match list hash, or mutable prediction publication ID.
Tournament and season are both included even though a season relates to a
tournament, making conflicts diagnosable and preventing ambiguous external use.

## Multi-match provenance plan

FC-007B.1 `ContentMatchProvenance` is sufficient for Round in 60. It provides:

- explicit contiguous zero-based order through the attachment service;
- a protected canonical `Match` relation;
- an optional protected exact `PredictionSnapshot` relation;
- uniqueness of both position and match within a content item; and
- lifecycle locking once rendering begins or any render attempt exists.

A pure result recap should pin every included result `Match` in display order and
leave every `prediction_snapshot` null. Snapshots are neither required nor desirable
when no claim uses a prediction.

If an “Upset of the Round” claim is included, pin the exact snapshot used for every
match evaluated for that claim, not just the winning upset. That preserves the
comparison set. The future builder must require `created_at`, `generated_at`, and
`data_cutoff_at` all strictly before kickoff and validate `markets.v1` with a complete
`match_result` group. The existing provenance option checks pre-kickoff
`created_at`; the builder must enforce the other two timestamps as the current
Weekend Radar eligibility path does. No provenance schema change is required.

## Deterministic result order

Use canonical kickoff ascending, then canonical `Match.id` ascending. This is simple,
auditable, stable for identical persisted inputs, and already matches the public
match-query ordering convention. Do not use database insertion order, editorial
importance, provider fixture order, or the story metric for the base card list.

If kickoff corrections occur before generation, the current canonical facts decide
the order. Once attached, `ContentMatchProvenance.position` preserves that generated
order even if upstream data changes later.

## Biggest result

Current scores support a deterministic, fact-only “Biggest Result.” Among eligible
finished scored matches, choose the first after sorting by:

1. absolute goal difference, descending;
2. total goals, descending;
3. kickoff, ascending; and
4. canonical Match ID, ascending.

This does not claim importance, surprise, dominance, or an upset. If every match is a
draw, it deterministically selects the highest-scoring draw and remains factually
accurate under the defined metric. The payload/script should disclose the metric as
“biggest winning margin” when a winning margin exists; a neutral “highest-scoring
result” label is clearer for an all-draw round.

## Upset of the Round

`PredictionSnapshot` can support the calculation **conditionally**, but an upset is
not universally available:

- snapshots are immutable and tied to a canonical Match;
- timing fields allow a strict pre-kickoff check;
- `markets.v1.match_result` stores validated home/draw/away probabilities summing to
  one; and
- ordered content provenance can pin the exact snapshots used.

For each eligible match with a qualifying snapshot, derive the actual 1X2 outcome
from the final score and read its pre-match probability `p_actual`. Define upset
strength as `1 - p_actual` and choose the highest value, equivalently the lowest
`p_actual`. Ties use absolute goal difference descending, total goals descending,
kickoff ascending, then Match ID ascending.

To avoid hindsight selection, the snapshot set must be chosen by a rule independent
of results. A safe current-official rule requires the current publication to point to
the snapshot **and** `PredictionPublication.published_at`, snapshot `created_at`,
`generated_at`, and `data_cutoff_at` all to be before kickoff. Because the publication
pointer is mutable and keeps no selection history, a post-kickoff replacement cannot
prove what was official at kickoff and must make that match ineligible. Pre-existing
pre-match content provenance can also supply safe historical identity. If too few
round matches have comparable qualifying 1X2 snapshots, omit the upset story rather
than infer it.

## Story capability map

### Fact-safe now once round membership exists

These use only finished canonical matches and persisted scores:

- all result cards;
- total matches represented and exact omitted-status counts;
- total goals in the represented results;
- highest-scoring match (`home_score + away_score`);
- biggest winning margin (`abs(home_score - away_score)`);
- most goals by one team (`max(home_score, away_score)`);
- clean-sheet win (winner score greater than zero, loser score zero);
- highest-scoring draw;
- number of wins/draws and home/away wins; and
- conditional upset based on consistently selected, pinned pre-match snapshots as
  specified above.

Every story needs the same stable kickoff/Match-ID tie-break convention. Facts based
on optional `MatchStatistics` could be added only with an explicit completeness and
provider-selection policy; they are not minimum V1 facts.

### Requires new canonical data or analytics

- table position movement, a new leader, relegation-zone movement, title-gap change,
  or any “Table Impact” claim;
- competition-type, group-stage, knockout, playoff, or friendly detection without a
  configured tournament allowlist;
- attendance, injuries, transfers, manager narratives, title implications, records,
  rivalry importance, or editorial significance;
- possession/shots/xG superlatives without a separately defined normalized-statistics
  completeness contract; and
- “dominant,” “deserved,” “shock,” or “surprise” language without an explicit
  persisted metric satisfying the relevant evidence contract.

## Table and standings readiness

**RED.** No canonical standings/table model, standings snapshot, normalization path,
or application service exists in the repository. The inspected provider clients and
collectors also do not persist a standings endpoint. `CONTENT_ARCHITECTURE.md`
explicitly keeps standings outside the current deterministic content factual input
boundary.

The project therefore cannot safely state that a team moved from fourth to second,
became leader, entered a relegation zone, or changed a title gap. Reconstructing a
table ad hoc from `Match` rows would assume complete history, competition rules,
deductions, tie-breakers, awarded results, group/split structure, and effective
timing that the current schema does not establish.

Standings should be a separate future football-domain foundation task. It should
first design canonical competition scope and immutable/effective-dated table
snapshots with source traceability, position, played, points, goals, and relevant
zone semantics. Round in 60 must consume that application service later; it must not
calculate standings inside `content_engine`.

## League Pulse implications

The existing ordered match provenance is useful but insufficient for League Pulse.
League Pulse requires the same future canonical standings foundation, including
comparable before/after snapshots at explicit effective times and governed zone or
competition-rule semantics. It may also need canonical competition format/stage
metadata. Until then it is limited to score-only league facts and cannot honestly
make table-motion claims.

## Readiness matrix

| Capability | Rating | Reason |
| --- | --- | --- |
| Canonical tournament/season identity | GREEN | Required canonical relations exist |
| Canonical teams and kickoff | GREEN | Required relations/timestamp exist and relationships can be eager-loaded |
| Canonical result scores | YELLOW | Direct canonical columns exist but are nullable and have no period/shootout breakdown |
| Completed-match classification | YELLOW | Shared alias normalizer exists; stored status is free text and must be paired with both scores |
| Round/matchday identity | GREEN | Nullable canonical field, strict normalizer, migration, and composite lookup index implemented |
| Complete-round membership/denominator | YELLOW | Canonical membership is queryable; completeness policy/service remains to be implemented |
| Domestic-league restriction from persisted type | RED | No canonical competition type/stage fields |
| Domestic-league restriction by configured canonical allowlist | GREEN | Deterministic and provider-neutral, but operationally curated |
| Multi-match ordered provenance | GREEN | FC-007B.1 is sufficient |
| Score-only story metrics | GREEN | Deterministic from eligible canonical scores after round membership exists |
| Pre-match probability upset metric | YELLOW | Safe when qualifying snapshot timing/selection is proven; coverage and official history are not guaranteed |
| Standings / Table Impact | RED | No canonical standings foundation |
| Result-only Round in 60 after round foundation | GREEN | Existing query, content, and provenance boundaries can support it |
| Full concept including Table Impact | RED | Requires a separate standings foundation |

## Implemented canonical round foundation

FC-007B.3B implemented the smallest provider-neutral V1 change:

```text
Model: football.Match
Field: round_number
Type: PositiveIntegerField(null=True, blank=True)
Meaning: normalized ordinary-league matchday number within the canonical season
Index: composite (tournament, season, round_number)
```

The field must contain only the normalized integer, never an API-Football label,
fixture ID, SofaScore ID, or opaque provider token. Null means unavailable,
ambiguous, or unsupported; null rows are ineligible.

`normalize_round_number(label)` uses full-string, case-sensitive patterns and
returns `int | None` without guessing. Supported labels are `Regular Season - N`
and `Round N`, where `N` is a positive base-10 integer within the canonical database
field range. API-Football normalization passes `league.round` through this contract.

Examples accepted by deterministic fixtures are `Regular Season - 1`,
`Regular Season - 7`, `Regular Season - 38`, and `Round 5`. Empty or malformed
values and labels such as `Final`, `Semi-finals`, `Quarter-finals`, `Playoffs`,
`Group A - 3`, `Championship Round`, `Knockout Stage`, and `unknown` normalize to
null. The parser does not use a “last integer wins” rule.

SofaScore collectors preserve the full event JSON but do not currently assert or
extract a proven ordinary-round key. Its exact raw source contract must be
established with deterministic repository fixtures before normalization, so
FC-007B.3B leaves SofaScore-origin round values null. The content layer must never
read either provider JSON path.

This single integer is intentionally narrow. It supports allowlisted ordinary
league matchdays. If split stages, duplicate round numbers within a season, groups,
or playoffs must be supported, stop and design canonical stage identity rather than
overloading `round_number`.

## Raw data and normalization evidence

API-Football discovery passes each fixture row to `_upsert_fixture`. Canonical create
and refresh copy status and `goals.home/away` and now set `round_number` from a
strictly parsed `league.round`. `_base_fixture` continues to retain every top-level
fixture-row member except detailed event/lineup/statistics/player arrays in
`Match.raw_data["api_football"]`; raw responses are unchanged.

SofaScore normalization similarly persists full event JSON to `Match.raw_data` and
`RawMatchData` while promoting only selected identity, kickoff, status, and score
facts. It deliberately leaves `round_number` null because no inspected repository
fixture establishes an unambiguous ordinary-round source contract.

Round in 60 must query only canonical `round_number` and canonical match
facts. Any raw-to-canonical extraction or historical backfill belongs in `football`
normalization/`data_collector`, with no provider access from `content_engine`.

## Recommended implementation sequence

1. **FC-007B.3B canonical round foundation — complete:** nullable field, strict
   parser, API-Football create/refresh population, composite index, deterministic
   fixtures, and schema migration. No historical backfill was performed.
2. **FC-007B.3C — Round Completeness + Facts Service:** validate canonical
   tournament-season membership, duplicate team appearances, round sizes, statuses,
   score completeness, and deterministic fact construction.
3. **Separately authorized historical population:** only after a reviewed data plan;
   do not infer missing values or scan/backfill production data implicitly.
4. **Result-only Round in 60 implementation:** use the configured canonical league
   allowlist, one bounded all-members query, the closure policy above, kickoff/ID
   ordering, Match-only provenance, and fact-safe score stories. Omit Table Impact
   and optional upset from the minimum version.
5. **Optional upset enhancement:** preselect and pin consistently eligible pre-match
   snapshots before using the exact formula above; omit when comparison coverage is
   insufficient.
6. **Separate standings foundation:** design and implement canonical effective-dated
   standings before adding Table Impact or League Pulse. This is not part of the
   small round foundation or the result-only V1.
