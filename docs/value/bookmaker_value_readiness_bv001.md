# BV-001 — Bookmaker odds and value readiness

**Verdict: INSUFFICIENT_ODDS_HISTORY — insufficient verified evidence, not a
measured absence of odds in production. Data inventory is BLOCKED.**

This checkout does not contain `ApiFootballOddsSnapshot`, its migration, or an
API-Football odds ingestion implementation. Therefore its field semantics and
historical coverage cannot be established from repository evidence. Production
credentials and database contents were not accessed. Unknown measurements in
the generated artifact are JSON `null`, never fabricated zeros.

Preflight: branch `codex-development`, clean working tree, HEAD `158f5c7` (the
existing Telegram commit was left untouched). Ancestor milestone
`3ed20f65754d973a8f7a42d7668f70e07b3891fe` and
`artifacts/ml/ml007c_multi_market_walk_forward.json` exist. No `.codex/state.json`
was present. The artifact records source hashes and the baseline revision.

No historical ROI, yield, profit, drawdown, CLV, or EV was calculated. No betting
rules, bookmaker thresholds, production horizon, profile winner, or accumulator
strategy were selected. **2025 UNTOUCHED**, including blind odds inventory.

## ODDS SCHEMA

Source evidence: `football/models.py`, `data_collector/models.py`,
`predictions/models.py`, migrations in these applications, and
`data_collector/api_football/client.py`. The generator scans these applications'
Python source with AST, without importing models or provider clients.

| Entity | Repository evidence | Consequence |
|---|---|---|
| `ApiFootballOddsSnapshot` | No class or migration found | Every requested field remains unverified; do not invent SQL against a guessed table |
| `ApiFootballHistoricalCursor` | Only model in `data_collector/models.py` | Collection cursor, not odds history |
| `Match` | Canonical PK; timezone-aware `start_timestamp` under project settings | Join by canonical ID; stored current kickoff alone does not establish historical schedule revisions |
| `ExternalMatchId` | `match`, `provider`, `external_id`; unique provider/external ID | Resolve provider fixtures through canonical mapping, not team-name matching |
| `RawMatchData` | Unique match/provider/data_type; JSON `data`; `fetched_at=auto_now`; no odds DataType | Mutable fetch time and one row per type cannot establish append-only odds history; leave raw data unchanged |
| `ProspectiveBet` | Match FK; `oddspapi_fixture_id`; bookmaker string default `pinnacle`; `market=home_team_over_1_5`; `market_id=10226` | Separate legacy OddsPapi strategy storage, not evidence for API-Football or the three requested modelling markets |

`ProspectiveBet` also stores `kickoff`, `target_decision_time`, auto-added
`recorded_at`, nullable float `over_odds`/`under_odds`, `quote_changed_at`,
`quote_age_seconds`, decision/reason and JSON `raw_odds`. It has no separate
selection/line columns: the pair and line are implicit in its fixed market.
Uniqueness is `(match, strategy_version)`, and the command uses `get_or_create`.
There is no append-only multi-snapshot series for a strategy/match. It also
contains model, EV and settlement fields; BV-001 does not query those fields or
reuse that strategy's decisions.

## SNAPSHOT SEMANTICS

API-Football canonical linkage, fixture ID, fetch timestamp, provider timestamp,
bookmaker identity, market identity, selections, line, decimal prices,
availability/empty responses and raw provenance are all **UNVERIFIED**.

The proposed research observation timestamp is the immutable time when the
response became available to Magicscore, conservatively at response completion.
A provider quote-change timestamp is separate metadata; it cannot make a quote
fetched later retrospectively available. File mtime, backfill time, `updated_at`,
final odds, or a current latest-row query are not substitutes for historical
availability. `recorded_at` is insertion time, not proof of fetch completion.

Require `fetched_at < kickoff` and `fetched_at <= decision_time < kickoff`.
Preserve original kickoff and schedule-revision provenance. A rescheduled
match's current kickoff must not silently reclassify an earlier in-play price
as pre-match. Provider active/suspended/in-play status must be preserved and
checked where available. Timestamp-safe does not by itself prove executability.

Snapshot identity is `(canonical_match_id, provider, provider_fixture_id,
bookmaker_id, target_id, line, fetched_at, raw_ref)`. A complete set additionally
has identical kickoff and bookmaker display metadata. `raw_ref` must identify
one response envelope, not one selection. Never compose a set across sources,
timestamps, lines, bookmakers or response envelopes. Conflicting equal-time
snapshots fail closed.

The executable checks are synthetic contract verification, not a real-provider
adapter. They do not claim that a populated `Quote` has verified provenance.
Empty provider responses need an availability envelope in the future adapter;
an empty list cannot represent a timestamped observation in this prototype.

## BOOKMAKERS

The prospective command hardcodes OddsPapi `pinnacle`. This proves a code path,
not one measured bookmaker in the development database. Distinct IDs/names,
counts, duplicate IDs, names per ID, IDs per name, aliases, coverage by kickoff
year, and availability by market are **UNKNOWN**.

Version identity as `(provider, provider_bookmaker_id)`; names are display
metadata. Do not equate a name with a numeric ID or merge similarly named
bookmakers. Repeated prices are not duplicate bookmaker identities. Ambiguous
name changes need explicit reviewed alias metadata; never fuzzy matching.

Specific-bookmaker no-vig is conceptually possible for a complete valid set.
A cross-bookmaker median or consensus is unproven until simultaneous coverage,
staleness, membership, weights and handling of missing selections are audited.
No method is chosen. Future consensus needs its own version and component
snapshot IDs, not a fabricated bookmaker ID. A median of each selection's
probability need not sum to one; any renormalization must be explicit.

Best-price feasibility is also unproven. Compare only operationally available
quotes at the same cutoff under one versioned staleness policy. Do not take the
best price from arbitrary times before kickoff or across future snapshots.

## MARKETS

The local **metadata-only** catalogue `cache/oddspapi/markets_football.json`
provides these exact OddsPapi IDs (sport 10, fulltime). It was read without any
fixture or outcome data. These IDs are **not API-Football IDs**.

| Target | Existing canonical `markets.v1` namespace | OddsPapi ID / name | Exact selection IDs → canonical selection | Canonical line |
|---|---|---|---|---|
| 1X2 | `match_result` | 101 / Full Time Result | 101→HOME, 102→DRAW, 103→AWAY | null |
| BTTS | `both_teams_to_score` | 104 / Both Teams To Score | 104→YES, 105→NO | null |
| OVER_1_5 | `total_goals` | 108 / Over Under Full Time | 108→OVER, 109→UNDER | `1.5` |
| OVER_2_5 | `total_goals` | 1010 / Over Under Full Time | 1010→OVER, 1011→UNDER | `2.5` |
| OVER_3_5 | `total_goals` | 1012 / Over Under Full Time | 1012→OVER, 1013→UNDER | `3.5` |
| HOME_OVER_1_5 | `team_totals.home` | 10226 / Over Under Team 1 | 10226→OVER, 10227→UNDER | `1.5` |
| AWAY_OVER_1_5 | `team_totals.away` | 10242 / Over Under Team 2 | 10242→OVER, 10243→UNDER | `1.5` |

The catalogue encodes line as numeric `handicap` (0 for non-line markets).
The proposed normalized contract uses exact half-goal text, consistent with
`predictions/services/snapshots.py`: e.g. `2.5`, not `2.50`. Decimal prices use
finite decimal arithmetic and must exceed 1. No fuzzy market names appear in
the mapping function. Other home/away lines require additional explicit
catalogue entries and settlement review. Team 1/2 must correspond to canonical
home/away through verified fixture identity, not a string similarity join.

API-Football names/IDs, selection encoding, odds representation, line parsing,
bookmaker catalogue and naming consistency remain blocked. Unknown provider
mapping is rejected. A future provider adapter must validate period, sport,
goals versus cards/corners, line, selection and settlement semantics before
producing a canonical research quote. Fulltime naming alone does not prove
regulation-time settlement, void/abandonment rules or AET/PEN treatment.

## DEVELOPMENT COVERAGE

Development is strictly `[2020-01-01, 2025-01-01)` by kickoff, not by fetch date.
No feature CSV, sidecar target value, prediction row, raw fixture, or database
outcome was read. The following are **reference modelling counts** from the
committed ML-007C population, not measured odds or prediction-export coverage.

| Kickoff year | BTTS / OVER_2_5 eligible modelling matches |
|---|---:|
| 2020 | 83,905 |
| 2021 | 133,806 |
| 2022 | 152,306 |
| 2023 | 161,653 |
| 2024 | 167,331 |
| Total | 699,001 |

ML-007C reports 708,312 source rows and 9,311 excluded rows. Do not use all
699,001 as out-of-sample predictions: training rows and validation rows differ.
The three validation years cover 481,290 eligible matches per market/profile.
The experiment stores aggregate results, not per-row forecast exports.

| Required measurement, for each of 1X2 / BTTS / OVER_2_5 | Result |
|---|---|
| Eligible prediction rows in audited export | UNKNOWN: no export audited |
| Rows with any odds | UNKNOWN |
| Rows with strict pre-kickoff odds | UNKNOWN |
| Coverage percentage | UNKNOWN; neither numerator nor export denominator proven |
| Rows with bookmaker-specific usable odds | UNKNOWN |
| Rows with multiple bookmakers | UNKNOWN |
| Rows with multiple snapshots over time | UNKNOWN |

1X2 eligibility must be obtained from its own verified development protocol and
row identities; do not substitute binary eligibility. For future row-level
coverage, enumerate each market/model/profile/fold population independently,
also reporting unique canonical matches to avoid profile/fold double counting.
Read only identity, kickoff and approved eligibility metadata, with a date-only
guard before any target-bearing access. Join to the verified sidecar identity
and ML-007C source hashes; do not recalculate eligibility from outcomes here.

All requested odds inventory is UNKNOWN: total/available/empty snapshots,
unique canonical matches/provider fixtures/bookmakers/markets/selections,
earliest/latest fetched_at, and snapshots by year. Report fetch-year separately
from kickoff-year: a 2026 fetch for a 2024 match is a post-kickoff observation,
not pre-match 2024 coverage. Count response envelopes separately from price rows
and complete bookmaker-market sets. Availability flags and empty payloads
need separate counts and consistency checks.

## TIME-TO-KICKOFF

`seconds_to_kickoff = kickoff - fetched_at`. Every distribution count is UNKNOWN.
Use disjoint bins: `<0` (post-kickoff), `=0` (also forbidden), `(0,1h]`,
`(1h,6h]`, `(6h,24h]`, `(1d,3d]`, `(3d,7d]`, `>7d`.
Report all timestamp-valid envelopes, then valid market-set populations
separately. Negative times must remain visible in the inventory and must never
enter pre-match research. Missing/malformed times belong in data-quality counts.

## FIXED HORIZON COVERAGE

| Horizon | Matches with latest valid observation at/before cutoff | Supported from stored history? |
|---|---|---|
| 24h | UNKNOWN | Unproven |
| 6h | UNKNOWN | Unproven |
| 1h | UNKNOWN | Unproven |

For each match/provider/bookmaker/market/line series, take the latest observation
with `fetched_at <= kickoff - horizon`; cutoff equality is permitted, kickoff
equality is not. Validate the selected complete set. A later unavailable,
invalid or incomplete observation blocks fallback to older prices. Do not
interpolate or carry future prices backwards. Report counts both overall and
by market/bookmaker and quote-age distributions: an arbitrarily old snapshot
satisfying a cutoff does not establish that the price remained executable.
No staleness limit or production horizon is selected in BV-001.

## OVERROUND

Complete 1X2 requires HOME/DRAW/AWAY; BTTS YES/NO; each total OVER/UNDER at exactly
one line, all in one contemporaneous bookmaker response. Compute descriptively
`q_i = 1 / decimal_odds_i`, `overround = sum(q_i) - 1`. Complete-set counts,
invalid-set counts, distribution and median overround are UNKNOWN. A negative
overround is a diagnostic, not automatically profit or evidence of fair prices.
No real prices were processed; synthetic test arithmetic is not market evidence.

## NO-VIG READINESS

Version: `proportional_no_vig_v1`; `p_i = q_i / sum(q)` using the complete set.
The executable contract verifies decimal arithmetic and normalization with a
finite-precision tolerance. Probabilities are margin-normalized estimates,
not proven fair probabilities. No exotic method, bookmaker comparison by
profitability, or production probability aggregator is implemented.

Empirical readiness is **UNPROVEN**. Incomplete sets can be counted, but cannot
produce no-vig observations. An individually valid price alone is insufficient.

## MODEL / ODDS JOIN READINESS

Canonical join: match ID, exact target, selection, line, plus fold/model/profile
identity. Check kickoff equality against verified provenance and provider
fixture mapping. Reject duplicate join identities rather than multiplying rows.

| Research model output | Bookmaker comparison |
|---|---|
| Ordered 1X2 H / D / A (`global_1x2_baseline.CLASSES`) | HOME / DRAW / AWAY respectively |
| Binary class 1 `btts_yes` | BTTS YES; NO explicitly `1 - p_yes` |
| Binary class 1 `over_2_5` | OVER 2.5; UNDER explicitly `1 - p_over` |

ML-007C checks binary classes `[0,1]` before interpreting probability column 1.
Never use max-class confidence as the positive-selection probability. The
synthetic alignment helper requires complete explicitly labelled probabilities,
including negative selections, and rejects swapped target families.

Preserve both **HGB CORE and HGB COMPACT**, with model/fold/run ID and exact
feature-profile version/hash. `CORE_COMPACT_DIFFERENCE_INCONCLUSIVE` remains
unchanged. Frozen 1X2 V1 and threshold 0.75 remain unchanged.

`PredictionSnapshot` already has generated/data/training cutoff timestamps,
model/version identifiers and `markets.v1`; reuse its vocabulary. Do not use a
current official-publication lookup for historical replay. PredictionEngine
results and OddsEngine observations must meet the same decision cutoff.
Historical research may reconstruct a forecast later, but must explicitly
distinguish reconstruction time from simulated availability, prove train/fold
separation, and prove every feature input was available at that horizon.
Pre-kickoff feature safety alone does not establish 24h feature availability.
Existing ML-007C aggregate metrics do not prove this alignment; no retraining
or historical EV population is produced in BV-001.

### Proposed `ValueObservation` v1 (design only)

| Fields | Contract |
|---|---|
| `schema_version`, `mapping_version`, `settlement_version` | Version all interpretations |
| `match_id`, `kickoff`, `kickoff_provenance` | Canonical identity, UTC and schedule evidence |
| `target_id`, `selection_id`, `line` | Exact mapping above, including side/period |
| `model_id`, `model_run_id`, `fold_id`, `feature_profile`, `feature_profile_hash` | Preserve model and both profiles |
| `model_probability`, `training_cutoff_at`, `data_cutoff_at`, `prediction_available_at` | Selection-aligned probability and point-in-time proof |
| `decision_time`, `decision_policy_version` | One explicit decision cutoff and staleness policy |
| `provider`, `provider_fixture_id`, `bookmaker_id`, `bookmaker_name` | Source identity, not consensus disguised as bookmaker |
| `odds_snapshot_time`, `provider_quote_time`, `raw_ref`, `snapshot_set_id` | Availability and provenance, provider time separately nullable |
| `seconds_to_kickoff`, `decimal_odds`, `availability_status` | Positive lead time and valid executable selection quote |
| `raw_implied_probability`, `no_vig_probability`, `no_vig_method` | One complete set, proportional method initially |
| `edge` | Future `model_probability - no_vig_probability` |
| `expected_value` | Future `model_probability * decimal_odds - 1` |

The last two fields remain unpopulated until timestamp alignment is proven.
No historical EV formula is executed, no outcome/ROI field is accepted by the
contract helpers, and no EV-based selection code is introduced. Selection
probabilities, odds and settlement definitions must refer to the same event.

## CLV READINESS

**Not currently possible on verified evidence.** This does not establish that
production has no usable pairs. Need a decision quote and a later strictly
pre-kickoff quote for the same bookmaker/market/line/selection, both with
availability provenance. `ProspectiveBet` uniqueness does not retain such a
series. No arbitrary closing timestamp or CLV calculation is chosen.

## EXPRESS READINESS

Legacy OddsPapi structures expose individual leg prices. No inspected model or
command evidences actual same-game parlay or accumulator quotes. Database
coverage is unmeasured. Multiplying cross-match leg prices might represent a
future advertised payout convention, but does not provide a joint probability
or EV; restrictions, void rules and executable combination quotes still matter.
No product, parlay EV, independence assumption, Bet Selector or Express Builder
is implemented. Same-match combinations remain out of scope.

## DATA QUALITY

Fail closed on null, zero, negative, <=1, NaN/infinite prices; malformed or wrong
line; unknown market/selection; duplicate selection; incomplete outcome set;
inconsistent match/fixture/bookmaker/source/timestamp; unavailable quote;
ambiguous equal-time observations; naive timestamps; and kickoff-or-later odds.
Observed counts for all categories are UNKNOWN.

Unrelated legacy issues discovered, reported without modification:

- `check_single_value.closing_price` permits `created_at <= kickoff` and
  chooses OVER and UNDER independently, potentially mixing times. Not suitable
  for the stricter BV-001 complete-set contract.
- `record_home15_prospective.extract_market` uses floats and `<=1` checks without
  a finite-number check; NaN/infinity require explicit rejection in a future
  independently scoped fix. Its name-based fixture matching is not canonical
  join proof.
- Provider client/legacy command imports call `load_dotenv`; the BV-001 runner
  never imports them. Existing legacy profitability commands are not executed
  and their presence is not a profitability claim for the frozen/challenger work.

## BLOCKERS

1. Missing API-Football odds implementation and migration in this checkout.
2. No operator-supplied schema or development odds inventory. Credentials and
   raw production data must remain outside Codex access.
3. No verified API-Football market/selection/bookmaker mapping or availability
   timestamp semantics. OddsPapi catalogue metadata cannot replace these.
4. No verified prediction/odds alignment, fixed-horizon feature availability,
   complete-set population, or bookmaker coverage.

This is a completed repository/contract audit with a blocked empirical phase;
it is not a completed historical odds inventory or authorization for BV-002.

## NEXT SAFE STEP

Obtain the source revision containing `ApiFootballOddsSnapshot` (including its
migration and writer), then implement the actual schema-specific metadata-only
2020–2024 inventory. Do not guess column or payload meanings or modify schema.
The operator can first run this single schema-discovery command, using an
operator-preconfigured libpq service named `magicscore_bv001_readonly` with a
read-only role. Do not send its credentials to Codex:

```bash
.venv/bin/python -m scripts.run_bv001 --schema-only --output /tmp/bv001_odds_schema.json
```

This command reads **information_schema only**, verifies READ ONLY and REPEATABLE
READ, uses a 60-second statement timeout, fetches batches, and always rolls back.
It neither requests odds/outcomes nor invokes Django, project settings, dotenv,
HTTP, collectors or arbitrary operator SQL. It does not perform the missing
coverage audit. Column names may include settlement field names; no values are
read. Connection errors are suppressed to avoid exposing connection details.
The operator command has not been executed against a real database by Codex.

The future real inventory should use aggregate SQL and one streamed response
scan, bounded to development kickoffs before payload extraction, without N+1
queries or whole-table JSON materialization. Return counts and quality summaries,
not provider payloads, secrets or outcomes. Document returned/scanned rows,
runtime and RSS; the current artifact records source-audit performance and
zero odds rows scanned, not performance of an unexecuted inventory.

If that audit establishes sufficient history and decision-time provenance,
proceed to **BV-002 — versioned no-vig / edge / EV research pipeline**. Otherwise
design a prospective collection policy: append-only response envelopes including
empty/unavailable observations; exact IDs and market sets; immutable response
completion timestamps; UTC kickoff revisions; quota-aware scheduled fetches
covering candidate horizons and later pre-kickoff observations; active/suspended
status; provider timestamps; raw provenance and retention. Sampling frequency,
bookmakers, staleness limits and operational horizon require separate decisions.
This is a policy outline only: no collector or schema changes are authorized here.
Preserve all current prediction work without fabricating historical profitability.

### Reproduction and validation

```bash
.venv/bin/python -m unittest tests.safe.test_bookmaker_value_readiness
.venv/bin/python -m scripts.run_ml007c --test
.venv/bin/python -m scripts.run_bv001 --output /tmp/bv001_source_audit.json
```

The runner refuses existing outputs. Sorted JSON has no NaN; the audit payload
is deterministic for identical source. Runtime/RSS are explicitly operational
and variable. Source revision changes only when Git HEAD changes. Synthetic
tests cover the required probability, complete-set, identity, cutoff, leakage,
2025, no-profitability, read-only rollback and protected-file invariants.
The existing ML-007C test runner blocks network, PostgreSQL and dotenv and uses
only synthetic model tests; running it with `--test` does not run real research.
No database changes, migrations, new dependencies, serving changes or model
artifact replacements are involved.

Execution evidence: **25 BV-001 tests passed** (1.039s) and **75 existing safe
ML-007 tests passed** (3.990s). `git diff --check` passed. The generated source
audit inspected 154 Python files in 0.321s, with peak process RSS 22.32 MiB and
zero odds rows scanned. Database requests: 0; external API requests: 0. The
committed JSON is approximately 12 KB. Initial synthetic normalization testing
exposed Decimal rounding below one; the assertion now checks the documented
finite-precision tolerance rather than demanding impossible exact equality.
