# Highlightly + GOAL API daily research campaign

Campaign date: 2026-10-09 (Europe/Kyiv)

Code base: `a08752e5144f718e4d50632c2eeb6b3b34c22521`

HTTP window: 2026-10-09 20:39:40Z–20:45:39Z

Mode: research-only, append-only RAW, no production scheduling or identity writes

## Decision

**GOAL API is worth admitting as a targeted statistics/lineup fallback.** In the
334 enriched matches, it supplied at least one capability that was not
quality-usable in local API-Football RAW for 230 matches: **23.0 useful
increment matches per 100 requests**. The gain is team statistics, complete
starting XIs and a small event increment. It did not supply match player stats,
xG or momentum.

**Highlightly is not efficient enough for broad daily collection, but is worth
a narrow xG/statistics research route.** It supplied a measurable increment on
5 of 22 enriched matches: four team-stat gaps and one Brazilian Serie B match
with non-null player xG/xA, or **5.05 useful increment matches per 100
requests**. Lineups were usable in only 1/22 samples. A future collector should
target only known API-Football xG/stat gaps, especially Brazilian Serie B, and
should not spend quota on generic lineup calls.

Neither source should become an automatic production collector from this
campaign. GOAL needs a v2 RAW executor plus normalization/replay admission;
Highlightly still needs a stable identity path and a player-box-score
normalizer. No verified identity was created automatically.

## Preflight and safety findings

- Credentials for both providers exist in the production environment file.
  Only presence was tested; no credential value is stored in the campaign,
  ledger, report or commit.
- Highlightly has no cron/systemd collector. Its documented free Basic plan is
  100 requests/day and exposes remaining quota in
  `x-ratelimit-requests-remaining` ([pricing](https://highlightly.net/football-api/),
  [quota headers](https://highlightly.net/football-api/documentation/getting-started/pagination/)).
- `magicscore-goal.timer` is installed for 06:15, 12:15, 18:15 and 23:15
  Europe/Kyiv. The observed 23:15 run failed before HTTP because
  `goal_cycle.sh` passes `--limit 1500` while `collect_goal_api` accepts at most
  100. Its 24-hour database sum is therefore not a reliable account-level
  quota ledger.
- GOAL documents per-key daily headers, a Unix reset timestamp, and a 429
  `Retry-After` ([rate-limit documentation](https://goal-api.com/documentation)).
  It exposes fixtures, details, events, lineups and team statistics, but no
  fixture player-stat endpoint or momentum endpoint in the current reference.
- Highlightly documents match detail/events, match statistics, lineups and a
  player box score. xG/xA are optional fields in the box score
  ([box-score documentation](https://highlightly.net/football-api/documentation/box-score/)).
  Match detail already contains events, so the campaign did not duplicate it
  with `/events/{id}`.
- API-Football and Promiedos comparisons used only local PostgreSQL/RAW. No HTTP
  request was made to either comparison source.
- BSD, Product Sync, cron/systemd, legacy collectors, production PostgreSQL and
  `/data/projects/football_predictor` were not modified.

The production `.env` is dotenv-compatible but not safe to `source` as shell.
Operational scripts should continue to use systemd `EnvironmentFile` or a
dotenv parser. A manual preflight attempt demonstrated that a shell parse error
can echo a secret; the exposed Django secret should be rotated separately.

## Request and quota ledger

| Provider | Limit observed | Used by campaign | Successful | Errors | Remaining | Reset |
|---|---:|---:|---:|---:|---:|---|
| Highlightly | 100/day | 99 | 99 | 0 | 0 | Exact timestamp not supplied by API; documentation says daily |
| GOAL API | 1,000/day | 1,000 attempts | 999 | 1 × 429 | 0 | `1791590400` = 2026-10-10 00:00:00Z / 03:00 Kyiv |

Highlightly's first campaign response reported remaining=98, proving that one
request had already been consumed before the campaign. Collection therefore
stopped after 99 campaign calls at remaining=0.

GOAL's first response reported remaining=999. Attempt 1,000 received 429 with
`Retry-After: 11661`; the collector stopped immediately and did not retry or
bypass the limit. There were no 401 or 403 responses.

Authoritative ledgers and safe per-response metadata:

- `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/highlightly/request_ledger.ndjson`
- `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/goal_api/request_ledger.ndjson`
- `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/highlightly/checkpoint.json`
- `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/goal_api/checkpoint.json`

Every ledger row includes timestamp, method, endpoint, non-secret parameters,
HTTP status, sanitized quota headers, capability, external match/tournament
IDs, content SHA-256, byte size and RAW path.

## Coverage matrix

### Discovery and overlap

| Metric | Highlightly | GOAL API |
|---|---:|---:|
| Requests | 99 | 1,000 |
| Provider-unique fixture rows | 932 | 3,600 |
| Tournament IDs sampled | 8 | 12 |
| Enriched matches | 22 | 334 successful |
| Enriched matches mapped conservatively to canonical | 22/22 | 334/334 |
| Enriched API-Football fixture overlap | 22/22 | 334/334 |
| Promiedos overlap in local Foundation | 1/22 | 0/334 |
| Useful increment matches | 5 | 230 |
| Useful increment matches / 100 requests | **5.05** | **23.0** |

GOAL carries an `apiId` in the API-Football identifier space: 3,592/3,600
discovered rows already had a local API-Football identity. Eight missing shared
IDs are fixture candidates in Brazil Serie C and Uruguay Segunda, not verified
new identities; they remain in `local_overlap.json` for manual review.

Highlightly has no shared identifier. The 22 enriched rows were matched
offline by ordered normalized team names and kickoff within ten minutes. All
22 produced a single canonical match; no link was persisted.

### Capability quality

| Capability | Highlightly | API-Football quality on same H sample | GOAL API | API-Football quality on same GOAL sample |
|---|---:|---:|---:|---:|
| Team match statistics | 18/22 | 14/22 | 305/334 | 84/334 |
| Lineups with players on both sides | 1/22 (0 full XI) | 21/22 | 291/334 full XI | 215/334 full XI |
| Events | 22/22 inside detail | 22/22 | 260/294 requested | 299/334 |
| Player match statistics | 14/22 box scores | 14/22 | Not exposed | 84/334 |
| Non-null xG/xA | 1/22 | 0/22 | 0/334 | 0/334 |
| Momentum | Not present in captured detail | Not evaluated | Not exposed | Not evaluated |

Exact incremental capability counts (set differences, not subtraction of
aggregate totals):

| Increment beyond quality-usable API-Football RAW | Highlightly | GOAL API |
|---|---:|---:|
| Statistics | 4 | 222 |
| Lineups | 0 | 82 |
| Events | 0 | 18 |
| Player match stats | 0 | 0 |
| xG/xA | 1 | 0 |
| Union of matches with any increment | **5** | **230** |

GOAL returned 3,800 full-time stat rows, 291 complete starting-XI pairs and
661 events. Highlightly returned 561 team-stat rows and 607 player rows; 14
box-score responses were populated, but only one contained non-null xG/xA.

## League and historical depth

The admission board deliberately mixed South America, Europe and lower tiers:

- Highlightly: Argentina Primera Nacional, Brazil Serie B/Serie C, Colombia
  Primera B, Chile Primera B, England National League, Spain Segunda and
  Ukraine Persha Liga; sampled 2020 and 2026 where configured.
- GOAL: the same South American/lower-tier theme plus England Championship and
  League One, Peru and Uruguay Segunda; 12 league IDs, three 100-row pages each.

Highlightly's campaign fixture years span 2020–2026 and demonstrate at least
six seasons of accessible history. Quality is highly league-dependent: the one
non-null xG/xA sample was Brazil Serie B match `1294277323`.

GOAL's league-fixture route returned rows dated 2025–2027 in this campaign,
despite paging to offset 200. Read-only preflight of already-existing
2026-10-06 GOAL research RAW provides the deeper evidence:

- Spain Segunda: 96 samples across 2019/20–2026/27; 81 had team stats and 82
  had full XIs; none had player stats.
- EPL, La Liga, Bundesliga, Serie A, Ligue 1 and UCL: 144 samples across four
  seasons; 142 had team stats and 142 had full XIs; none had player stats.

Thus GOAL has real historical depth, but the documented/current
`/leagues/:id/fixtures` pagination is not a reliable season selector by itself.
A production research route must explicitly validate season/date semantics
before spending a daily quota.

## Suitability for causal historical features

Both providers can support lagged, match-complete features: shots, possession,
attacks, set pieces, cards, events and starting-XI availability from match *t*
may be used only for predictions strictly after match *t* ended. GOAL's large
statistics/lineup increment makes it useful for opponent-form and roster-
continuity histories in lower tiers.

Highlightly's player box score is more interesting for model research because
it can add xG/xA, ratings, duels, passes and minutes. The observed density is
too low for a general feature family, but the Brazil Serie B result justifies a
targeted gap backfill.

Historical responses fetched today do not prove what was available at the
original prediction timestamp. Provider corrections and backfills can create
retrospective availability bias. Safe model use therefore requires:

1. retain `fetched_at`, source match time and immutable RAW;
2. build features only from earlier completed matches;
3. never use current fixture detail, forecast/prediction fields or post-match
   values for the same target match;
4. label retrospective-only fields separately from prospectively captured
   fields;
5. validate identity manually before normalization/admission.

Neither campaign produced a causal live momentum history. GOAL does not expose
momentum, and no usable Highlightly momentum object appeared in the captured
detail payloads.

## RAW examples and reproducibility

Representative responses:

- Highlightly fixture page:
  `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/highlightly/raw/0002_fixtures_b2142e732530.json`
- Highlightly team statistics:
  `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/highlightly/raw/0004_statistics_2ab735855475.json`
- Highlightly populated player xG/xA box score:
  `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/highlightly/raw/0021_player_box_score_8ed76de86d50.json`
- GOAL team statistics:
  `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/goal_api/raw/0038_statistics_c7d0246f4373.json`
- GOAL full lineup:
  `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/goal_api/raw/0039_lineups_874bb6ac7f99.json`
- GOAL events:
  `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/goal_api/raw/0040_events_c32ff2a7360a.json`
- Final offline matrices:
  `/data/staging/magicscore_provider_v22/daily_research_2026-10-09/coverage_matrix.json`
  and `local_overlap.json`.

Re-run after the next daily reset (the default output directory is date-scoped):

```bash
python scripts/provider_research/daily_source_campaign.py \
  --provider all \
  --env-file /data/projects/football_predictor/.env \
  --execute
```

The collector uses an exclusive lock, atomic checkpoint, request-key
deduplication, replay from saved RAW on resume, hard ceilings of 100 and 1,000,
and fail-closed quota handling. It stops on 401/403; on 429 it records
`Retry-After` and stops without retrying. It never imports Django or writes a
database. The offline analyzers are:

```bash
python scripts/provider_research/analyze_daily_source_campaign.py CAMPAIGN_ROOT
/data/projects/football_predictor/.venv/bin/python \
  scripts/provider_research/export_local_overlap.py CAMPAIGN_ROOT
```

## Concrete next steps

1. **GOAL API — conditional GO.** Build a v2 executor for statistics and
   lineups only, routed to canonical matches already verified through the
   shared API-Football ID. Start with lower-tier API-Football quality gaps;
   retain a reserve for the installed background timer or disable that timer
   only through a separate operational change. Do not add xG/player/momentum
   expectations.
2. **Highlightly — narrow research GO, broad collection NO-GO.** Query only
   known statistics/xG gaps, initially Brazil Serie B. Add a box-score
   normalizer and a reviewed identity workflow before any admission. Skip
   generic lineup calls until league-level diagnostics predict usable XIs.
3. Fix the existing GOAL schedule's invalid `--limit 1500` separately. Do not
   enable either new collector automatically as part of this research commit.
4. Rotate the Django secret exposed by the shell-unsafe preflight attempt and
   document that production `.env` must never be sourced by a shell.
