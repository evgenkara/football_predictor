# BV-002A — Live odds stream audit and normalization readiness

Status: **COLLECTOR_SEMANTICS_BLOCKING** for a fixed-horizon prospective observation pipeline.
The existing stream is a plausible source for normalization at its **actual** capture times.
Empirical readiness for **1X2, BTTS and OVER_2_5 remains PENDING_OPERATOR_AUDIT**, separately
for each market. No profitability, EV, bet selection, training or 2025 evaluation was performed.

The checked-in `artifacts/value/bv002a_live_odds_audit.json` records source findings and
user-supplied production facts. It is **not an executed live database audit**. Unknown
bookmaker/market counts are null, not measured zeros. The operator script emits a separate
compact JSON report with measured inventory and candidate normalization diagnostics.

## Preflight and source reconciliation

Worktree was clean on `codex-development`, HEAD `9ec27898721f5d7855eb90fa20f2722da400c09d`.
BV-001 `9ec2789` and ML-007C `3ed20f65754d973a8f7a42d7668f70e07b3891fe` exist.
No merge, cherry-pick, fetch, model recreation or migration was needed. Local tracking ref
`origin/main` was inspected at `c931ef1d050de1a3f9cbe1bd5a44da5041af5c9c`;
this does not establish the exact revision deployed in production.

Commits on that inspected main lineage containing `ApiFootballOddsSnapshot`:

| Commit | Role |
|---|---|
| `d3b0bf6` | Introduces prospective context models, migration, collector and unattended integration |
| `3866bc7` | Adds odds pagination quota/resume test coverage; inherits the model |
| `c931ef1` | Fixes recent API-Football quota guard; inherits the model |

The model is absent from `codex-development`. Source files below refer to the pinned
`origin/main` revision, rather than files silently copied into this checkout:

| Responsibility | Source |
|---|---|
| Model | `predictions/models.py::ApiFootballOddsSnapshot` |
| Table owner | `predictions/migrations/0004_apifootballinjurysnapshot_apifootballoddssnapshot.py` |
| Default table | `public.predictions_apifootballoddssnapshot` |
| Writer | `data_collector/api_football/prospective.py::ProspectiveContextCollector` |
| Command | `data_collector/management/commands/collect_api_football_odds.py` |
| Shared CLI | `data_collector/management/commands/_prospective_context.py` |
| HTTP/quota client | `data_collector/api_football/client.py::ApiFootballClient.get` |
| Unattended entry | `scripts/api_football_unattended.sh`, stage 4 |

The migration depends on main-line `0003_remove_apifootballpredictionsnapshot_predicted_away_goals_and_more`.
It owns both injury and odds tables. Applying this migration from a divergent branch is
outside scope. The artifact pins SHA-256 digests of the inspected sources.

## Production evidence supplied by the operator

| Inventory | Supplied observation |
|---|---|
| 2020–2024 snapshots | 0 |
| 2026 snapshots / unique matches | 2,843 / 2,843 |
| Available / unavailable | 1,948 / 895 (difference of supplied totals) |
| Label | T24 only |
| First capture / last observed capture | 2026-09-02 / 2026-09-09 |
| Capture lead time | approximately 6.27–29.58 hours |

These figures demonstrate prospective collection, not historical odds backtest coverage.
They have not been independently queried here. The new audit has the fixed scope
`kickoff >= 2026-09-01T00:00:00Z`; it never scans older years to re-prove their counts.
The provided 2026 inventory and this exact kickoff-filtered population are not assumed identical.

## Operator execution

Configure a **SELECT-only PostgreSQL role** and a libpq service named
`magicscore_bv002a_readonly` outside the repository. Grant access only to the audited table;
use the operator's existing secure credentials mechanism. Codex must not receive or load
those credentials. No project `.env`, Django settings, ORM, collector or application startup
is loaded by the script.

From this checkout, with the existing environment containing psycopg:

```bash
.venv/bin/python -m scripts.run_bv002a --operator-live > /tmp/bv002a_operator_audit.json
```

Choose a fresh local output path if preserving an earlier run. The command has no output
file or production write interface; shell redirection is the operator's local responsibility.
It prints only compact aggregate JSON. On failure, stdout is empty and the error is generic;
connection details and raw payloads are not echoed. Do not share a partial/empty file as results.

The dedicated connection defaults to read-only. Before selecting data, the script sets and
checks **REPEATABLE READ / READ ONLY**. It has 60-second statement, 5-second lock and
120-second idle transaction timeouts, uses a server cursor with 32-row fetches, and executes
**ROLLBACK in finally**, including on parsing/fetch failure. It never commits. No arbitrary SQL,
table, date, filter, score field or provider endpoint can be supplied. Only snapshot columns
are selected; no match table join or outcome access is needed. Accumulators scale with unique
snapshot/match/bookmaker/market identities and complete-set counts, not retained raw payloads.
The scan still consumes production read/JSON-transfer resources; the actual cost is unmeasured.

Repeatable read gives one consistent view per execution. Later executions can legitimately
change as new snapshots arrive. The report includes a completion timestamp; input ordering,
quantile interpolation and normalization identities are deterministic for unchanged rows.
Live output must be reviewed before replacing the pending evidence in the checked-in artifact.

## Raw structure and sanitized schema

Collector-proven envelope paths:

- One page: `$.response[]`.
- Multiple pages: `$.pages[].response[]`; wrapper `$.pagination` contains `current`,
  `total`, `pages_captured`. Each original page is retained once, without an extra merged response.
- Each page's `$.paging.current` / `$.paging.total` describes pagination.

Within each response row, candidate provider paths are:

| Field | Relative JSON path |
|---|---|
| Fixture identity | `.fixture.id` |
| Optional kickoff metadata | `.fixture.date`, `.fixture.timestamp` |
| Optional league metadata | `.league.id`, `.league.name`, `.league.country`, `.league.season` |
| Bookmaker identity/name | `.bookmakers[].id`, `.bookmakers[].name` |
| Market identity/name | `.bookmakers[].bets[].id`, `.bookmakers[].bets[].name` |
| Selection and embedded total line | `.bookmakers[].bets[].values[].value` |
| Optional explicit line | `.bookmakers[].bets[].values[].line` |
| Decimal price | `.bookmakers[].bets[].values[].odd` |
| Response source update | `.update` |

Sanitized, source-informed structural schema (not a sampled live payload):

```text
response: array<object {
  fixture: object {id: provider_id, date?: timestamp, timestamp?: number},
  league?: object {id?: provider_id, name?: string, country?: string, season?: number},
  update?: timestamp,
  bookmakers: array<object {id: provider_id, name: string,
    bets: array<object {id: provider_id, name: string,
      values: array<object {value: string, odd: decimal_text, line?: number_or_text}>}>}>
}>
```

The operator report counts observed allowlisted paths and envelope forms. It does not emit
fixture identities, league names, raw values, error messages or full responses. Pagination gaps,
ambiguous wrappers, provider error metadata and malformed structures are reported and rejected.
Fixture identity must agree with the snapshot's fixture ID before a set is usable.
The stored `source_updated_at` is the **latest parseable response update across pages**, not
necessarily the source time of every quote. Per-response update provenance must be retained.
Malformed/future update timestamps are counted as metadata concerns; they do not substitute
for `captured_at`. Malformed or conflicting response updates within a selection set are rejected.
Pages are fetched serially; the collector proves membership in one capture operation, not
an atomic provider-wide instant. No finer temporal guarantee is claimed.

## Bookmakers, markets and fail-closed candidate mappings

Inventory covers available snapshots. Bookmaker IDs are exact provider IDs; names are display
metadata. Missing IDs are not replaced by name keys. The report lists all IDs/names, one-ID
aliases, shared names across IDs, snapshot/match coverage and rankings by both measures.
Names are not automatically merged. Per-bookmaker target coverage is included for all
bookmakers; the first entries in the snapshot ranking identify the major observed books.

Every valid bet ID/name pair is inventoried, including unknown markets, with distinct snapshot,
match and bookmaker counts. Unknown markets remain inventory-only. Candidate target mapping:

| Target | Pre-match bet ID | Exact expected name | Exact selection values → canonical |
|---|---|---|---|
| 1X2 | 1 | Match Winner | Home → HOME; Draw → DRAW; Away → AWAY |
| BTTS | 8 | Both Teams Score | Yes → YES; No → NO |
| OVER_2_5 | 5 | Goals Over/Under | Over 2.5 → OVER; Under 2.5 → UNDER; line = 2.5 |

These are versioned **candidates**, not verified live mappings. Main's synthetic tests provide
partial evidence for IDs 1 and 5, not a complete provider catalogue. The public
[API-Football documentation](https://www.api-football.com/documentation-v3) was consulted,
but its content was not extractable through the documentation tool; it is not cited as proof
of these IDs. No `/odds/bets` or other provider API request was made. Operator-observed exact
ID/name/value agreement and review of the provider's pre-match semantics are required before
promoting `api_football_prematch_candidate_v1` to a production mapping. In-play IDs are not accepted.
No fuzzy matching, lowercasing, alias merge or fallback to a similarly named market occurs.

Each snapshot/bookmaker/target/line is evaluated independently, across all validated pages.
Duplicate selections reject the entire set, even at identical prices. Unknown selections,
ID/name disagreements, unexpected explicit lines, missing selections and invalid prices also
reject it. Recognized other total lines remain outside the 2.5 group; they cannot fill a
missing 2.5 side. A rejected group is counted as `incomplete_sets` (including invalid or
ambiguous sets), with nonexclusive reason counts. A wholly absent market contributes to
missing coverage, not an invented incomplete group.

Prices must be ordinary finite decimal text/numbers, strictly greater than 1. Null, boolean,
NaN, infinity, zero, negative, <=1, exponent/underscore/comma/whitespace text and values not
representable in the compact numeric report are rejected with reason counts. Invalid price
selection counts and invalid-price set counts are separate. Overround quantiles use only
complete valid sets; finite nonpositive overround is reported rather than silently removed.

For each target, the report gives available distinct matches, matches/snapshots containing
any bookmaker, target observations and complete sets. Coverage fractions use distinct
complete **snapshots / all snapshots** and **complete snapshots / available snapshots**;
zero denominators yield null. Match counts are separately deduplicated. Per-bookmaker
fractions also use those global denominators, allowing comparison of each bookmaker's
contribution. They are not conditional coverage among only that bookmaker's matches.

## Point-in-time and availability

`captured_at < kickoff` is the hard gate. Stored lead hours are compared with the timestamp
difference using a documented one-second tolerance. A mismatched stored float is reported;
actual timestamps remain authoritative. Invalid timing prevents usable normalized sets.
The report gives median/p10/p90 and half-open bins [6,12), [12,18), [18,24), [24,30), other.
Exactly 30 hours is other. T24 is never converted into an exact 24-hour observation.

`available` in the collector means `bool(response_rows)`, not bookmaker or selection completeness.
An empty successful response creates `available=False`. Coverage-disabled/missing season
mappings are skipped before requesting odds and create no snapshot. Failed/malformed API
requests also normally create no row; they are outside the table's denominator.

The report separates available flags and exclusive structural categories: empty response,
malformed payload, no bookmakers, no bets, other. It also provides categories separately
for each availability flag. `other` includes an ordinary populated payload; it is not a
claim of provider failure. Empty responses do not establish whether missing odds arose from
publication timing, fixture coverage, bookmaker availability or another upstream reason.
No unsupported root cause is inferred.

## Critical T24 collector semantics

1. Candidates are selected once at collector start in `[now+6h, now+30h]`, ordered by kickoff.
   Capture time is recorded after all odds pages finish. Queuing and requests can reduce
   the lead time further; only pre-kickoff is rechecked, not a strict six-hour lower bound.
   This explains the broad possible range; supplied ~6.27–29.58h observations fit the window.
2. The unattended script runs recent sync, provider predictions, injuries, odds, then history.
   Prior stages and quota stops can affect capture timing. No cron/systemd schedule or actual
   production scheduler configuration was found in tracked main sources. **Cadence is unknown**.
3. Existing rows are excluded by `(match, snapshot_label)`, regardless of availability.
   Persistence is `get_or_create(..., defaults=...)`; the unique constraint permits one T24 row.
4. An unavailable saved attempt blocks later odds retry for that label. Later successful odds
   do not replace it. A competing collector that loses `get_or_create` also leaves it unchanged.
5. Failed fetches, partial pagination and quota pauses do not save partial rows. A later invocation
   may retry while the match remains eligible, refetching from page one. Coverage skips may also
   be reconsidered on later invocations. There is no page-progress cursor for odds snapshots.
6. HTTP 429 receives up to three retries (four attempts) by default, with Retry-After handling.
   Other HTTP/API errors raise. Per-fixture failures are caught and counted; the command does
   not automatically exit nonzero for those counters. The shell's three command attempts with
   300/600-second waits apply only to nonzero exits, not every missing snapshot.
7. The writer never updates saved rows, but the model has no immutable-save override or database
   update prohibition. **Insert-only writer behavior is not enforced database immutability**.
   Future provenance must detect/prevent edits through other writers.

Fixed T24/T6/T1 policies and unavailable-attempt semantics must be explicitly approved and
corrected before a horizon-based Value Engine. Normalizing existing observations at actual
capture timestamps remains a distinct, potentially feasible research use.

## No-vig and provider-neutral research contract

For each complete valid set, `q_i = 1 / decimal_odds_i`, `overround = sum(q) - 1`, and
`proportional_no_vig_v1 = q_i / sum(q)`. The report includes complete set count, median/p10/p90
overround and nonpositive cases. Invalid/nonfinite inputs are rejected before calculation;
`invalid_overround_sets=0` describes computations that passed those gates, not ignored prices.
This is a descriptive normalization method, not an estimate of profitability or proof of fair odds.

The pure audit helper constructs transient records only; no normalized production rows or
research dataset exports are written. Future provider-neutral contract:

```text
match_id, fixture_id
kickoff, captured_at, seconds_to_kickoff
provider, bookmaker_id, bookmaker_name
market_id, market_version, selection_id, line
decimal_odds
raw_implied_probability, no_vig_probability, no_vig_method
source_updated_at, raw_snapshot_id, provenance
```

Reuse `markets.v1` namespaces: `match_result`, `both_teams_to_score`, `total_goals`.
Selections use the uppercase research IDs above; total line is canonical string `"2.5"`,
other target lines null. Store original odds precisely; do not alter raw provider JSON.
Provenance includes mapping version, source response update and raw JSON path. A future
persisted projection should also pin source revision/content integrity and the decision-time
policy; the current model's raw payload is not provably immutable.

The deterministic observation SHA-256 encodes canonical match ID, raw snapshot ID, UTC capture
time, provider, fixture ID, bookmaker ID, market namespace/version, line and selection.
Bookmaker names and prices are not identity keys. Mutating a price under the same identity
must be a provenance conflict, never a replacement observation. Separate snapshots cannot
fill each other's selections; separate bookmakers cannot be pooled.

## Prediction alignment and future horizons

Current `codex-development` `PredictionSnapshot` already carries match, model/run/version,
feature/calibration version, generated_at, data_cutoff_at, training_cutoff_at, created_at,
code revision, artifact identity and versioned market probabilities. Its service validates
market completeness/probability sums and normal saves reject updates. Publication is a mutable
pointer to an immutable snapshot, so the current official pointer alone cannot prove what
was available at an earlier decision time.

Required future policy should be stricter than only a data cutoff:

```text
training_cutoff_at <= data_cutoff_at <= generated_at <= prediction_available_at
prediction_available_at <= odds.captured_at < kickoff
```

`prediction_available_at` needs durable evidence of creation/serving/recording availability;
`created_at` can support an approved recording-time policy but is not independently verified
here. Snapshot provenance and artifact identity must be present at decision time. Existing
constraints do not enforce this cross-system invariant or availability completeness. No
historical prediction is regenerated after reading odds and relabeled prospective.

T6 and T1 are feasibility assessments only. They need distinct immutable observations,
explicit eligibility/decision-time windows, scheduler cadence, unavailable-attempt/retry
policy and quota-aware prioritization. Adding different CLI windows alone still writes T24
and would not create three safe horizon observations.

Current odds command budget: 1,200 counted requests per invocation; 0.25-second minimum
spacing; reserve 100 based on provider remaining headers. A nonempty pending batch first
requests `/leagues`, then one `/odds` request per page per eligible fixture; no pending batch
means zero calls. Each retry/page checks budget and kickoff. The client increments its request
counter after `session.get` returns, so an exception before response is not included in that
counter. Missing quota headers leave remaining capacity unknown; the first request begins
without fresh remaining information. These are limitations, not capacity guarantees.

For horizon h and invocation r, measured demand would be:

```text
R(h,r) = coverage-request attempts if pending
       + sum(odds page attempts for eligible pending fixtures)
```

An ideal no-retry three-horizon stream uses three page collections per fixture rather than
one, plus coverage requests for each pending invocation. Incremental T6/T1 demand is the sum
of their actual page/retry/coverage attempts, not an invented matches-per-day figure.
Current shell budgets also include recent=400, predictions=1,000 (reserve 500), injuries=1,200
and historical=7,000; stage caps are not guaranteed allocations. Runtime quota headers,
other processes, pagination, scheduler frequency and retry demand must be measured before
capacity approval. Client daily-limit default 7,500 and minute-limit default 200 are configuration
defaults, not verified production capacity; `_wait` uses spacing, while actual rate exhaustion
relies on provider responses/429 handling. Quota guards were not changed.

## Validation, limitations and next step

Executed: 50 synthetic BV-002A/BV-001 tests; 75 safe ML-007A/B/C tests through
`scripts.run_ml007c --test`, with DB/network/.env blocked. Tests cover extraction, exact mappings,
all three complete sets, duplicate/mixed identities, invalid prices, probability sums,
overround, timestamps/bins, aliases, pagination, coverage, scope/outcome guards and transaction
rollback including failures. No production DB, provider API, migration or collection was run.
Public documentation browsing used no production secrets or API quota.

Next: the operator runs the single read-only audit and supplies its aggregate JSON, plus the
actual scheduler cadence/deployed revision through normal operational review. Review each
market's exact observed mapping and coverage separately. Fix collector semantics before
value calculations. Once time/provenance policy and empirical normalization readiness are
accepted, **BV-002B — prospective model/odds observation pipeline** is the next implementation
stage. No schema, collector, quota, existing normalization, serving, mobile/web API, frozen 1X2 V1,
ML-007A/B/C code or 2025 holdout changed. No push is authorized or performed.
