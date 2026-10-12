# Odds Sources Arena: implemented shadow canonical odds and fallback

## Boundaries and data ownership

This is an additive pipeline. `ApiFootballOddsSnapshot` remains unchanged and its
`raw_data` remains the immutable source of truth for API-Football T24 captures.
The provider snapshot models own receipt-level facts exactly as received. The
canonical layer owns queryable interpretations of those receipts; it must never
be used to reconstruct or overwrite raw payloads.

The implemented v1 path is deliberately one-way and shadow-only:

```text
API-Football
      |
      | missing usable odds
      v
OddsPapi / 1xbet
      |
      v
OddsPapiOddsSnapshot
      |
      v
CanonicalOddsQuote
      |
      v
SHADOW REPORT

Pinnacle
   |
   v
future sharp-reference / CLV pipeline
```

No Official Picks, production Arena, Opportunity Engine, or product API code
consumes `CanonicalOddsQuote` yet. No unattended collector is installed or
enabled. `1xbet` is the coverage fallback; Pinnacle remains a separate future
sharp-reference source.

The normalizer is versioned application code. A successful v1 normalization is
idempotently skipped on rerun. A future normalizer-version rebuild may replace
only derived quotes in a controlled operation; it must never edit a source
snapshot.

## Implemented `OddsPapiOddsSnapshot`

Place the model in `predictions`, beside `ApiFootballOddsSnapshot`:

| Field | Django field | Notes |
|---|---|---|
| `match` | `ForeignKey("football.Match", PROTECT, related_name="oddspapi_odds_snapshots")` | Canonical fixture |
| `fixture_id` | `CharField(max_length=128, db_index=True)` | OddsPapi fixture ID |
| `bookmaker` | `CharField(max_length=64, db_index=True)` | For example `1xbet` or `pinnacle` |
| `snapshot_label` | `CharField(max_length=16, choices=SnapshotLabel, db_index=True)` | `T24`, later `T6`, `T1`, `CLOSE` |
| `kickoff` | `DateTimeField(db_index=True)` | Kickoff believed at capture time |
| `captured_at` | `DateTimeField(db_index=True)` | Receipt time, not provider update time |
| `hours_to_kickoff` | `FloatField` | Consistent with existing snapshot models |
| `available` | `BooleanField(default=False, db_index=True)` | Requested bookmaker has usable markets |
| `market_count` | `PositiveIntegerField(default=0)` | Concrete market IDs for that bookmaker |
| `raw_data` | `JSONField(default=dict)` | Complete unmodified response/fixture receipt |
| `source_updated_at` | nullable `DateTimeField` | Provider fixture update time when present |
| `normalization_status` | `pending/success/error` | Retryable derived-data lifecycle |
| `normalization_error` | `TextField` | Last deterministic normalization error |
| `normalized_at` | nullable `DateTimeField` | Last completed normalization attempt |

`SnapshotLabel` defines all four planned values now, even though only T24 is
collected initially. Implemented constraints and indexes:

- `UniqueConstraint(fields=["match", "bookmaker", "snapshot_label"],
  name="uniq_oddspapi_match_book_label")`.
- Conditional `CheckConstraint(captured_at__lt=F("kickoff"))` for `T24`, `T6`,
  and `T1`. `CLOSE` is intentionally exempt so its later semantics are not made
  impossible by this migration; the report still exposes all timing violations.
- `Index(fields=["bookmaker", "snapshot_label", "kickoff"],
  name="oddspapi_book_label_kick_idx")`.
- `Index(fields=["available", "kickoff"],
  name="oddspapi_available_kick_idx")`.

No update-in-place collector path is allowed. A uniqueness conflict means that
the immutable scheduled observation already exists and should be reported, not
overwritten.

## Implemented `CanonicalOddsQuote`

One row is one quoted selection from exactly one immutable snapshot:

| Field | Django field |
|---|---|
| `match` | `ForeignKey("football.Match", PROTECT, related_name="canonical_odds_quotes")` |
| `provider` | `CharField(max_length=32, choices=ExternalProvider.choices, db_index=True)` |
| `bookmaker` | `CharField(max_length=64, db_index=True)` |
| `snapshot_label` | `CharField(max_length=16, db_index=True)` |
| `period` | `CharField(max_length=24, choices=Period.choices)` |
| `market_family` | `CharField(max_length=32, choices=MarketFamily.choices)` |
| `team_scope` | `CharField(max_length=16, choices=TeamScope.choices, default="NONE")` |
| `line` | `DecimalField(max_digits=9, decimal_places=3, null=True, blank=True)` |
| `selection` | `CharField(max_length=24, choices=Selection.choices)` |
| `decimal_odds` | `DecimalField(max_digits=10, decimal_places=4)` |
| `source_market_id` | `CharField(max_length=128)` |
| `source_updated_at` | `DateTimeField(null=True, blank=True)` |
| `captured_at` | `DateTimeField(db_index=True)` |
| `normalizer_version` | `CharField(max_length=32)` |
| `oddspapi_snapshot` | `ForeignKey(OddsPapiOddsSnapshot, PROTECT, related_name="canonical_quotes")` |

API-Football canonicalization and its optional source FK are intentionally not
implemented in v1. Two conditional uniqueness constraints handle line-less and
line-bearing OddsPapi outcomes without relying on SQL NULL equality, over:

```text
source snapshot, period, market_family, team_scope, line, selection
```

Also require `decimal_odds__gt=1`, and require `line IS NOT NULL` for `TOTALS`,
`ASIAN_HANDICAP`, and `TEAM_TOTAL`; require `line IS NULL` for 1X2, BTTS, and
Double Chance.

Recommended indexes are:

- `(match, market_family, period, team_scope, line, captured_at)` for consumers;
- `(provider, bookmaker, captured_at)` for provider/bookmaker studies;
- `(match, snapshot_label)` is intentionally not duplicated here: consumers join
  the source snapshot when label filtering matters;
- `(source_updated_at)` for movement/CLV ordering where the provider supplies it.

`captured_at` is copied from the source snapshot for efficient point-in-time
queries. `source_updated_at` is the provider's market update timestamp when
available and otherwise null. The normalizer must verify that `match`, provider,
and captured time agree with the linked snapshot.

### Canonical examples

| Provider market | `period` | `market_family` | `team_scope` | `line` | selections |
|---|---|---|---|---:|---|
| Full Time Result | `FULL_TIME` | `1X2` | `NONE` | null | `HOME`, `DRAW`, `AWAY` |
| Both Teams To Score | `FULL_TIME` | `BTTS` | `NONE` | null | `YES`, `NO` |
| Double Chance Full Time | `FULL_TIME` | `DOUBLE_CHANCE` | `NONE` | null | `HOME_DRAW`, `HOME_AWAY`, `DRAW_AWAY` |
| Over Under Full Time 2.5 | `FULL_TIME` | `TOTALS` | `NONE` | `2.500` | `OVER`, `UNDER` |
| Asian Handicap -0.25 | `FULL_TIME` | `ASIAN_HANDICAP` | `NONE` | `-0.250` | `HOME`, `AWAY` |
| Over Under Team 1 1.5 | `FULL_TIME` | `TEAM_TOTAL` | `HOME` | `1.500` | `OVER`, `UNDER` |
| Over Under Team 2 1.5 | `FULL_TIME` | `TEAM_TOTAL` | `AWAY` | `1.500` | `OVER`, `UNDER` |

OddsPapi's `Team 1` means the home team and `Team 2` means the away team. These
are semantic mappings from the cached official market dictionary, never string
guesses for “home” or “away”. For Asian handicap, choose one signed-line
convention and enforce it in normalizer tests; v1 preserves the official
definition's signed home-side line on both paired selection rows.

## T24 fallback collector

The manual command is `collect_oddspapi_fallback_shadow`. It uses the local
timezone date boundary, the unchanged API-Football usable definition
(`available`, `bookmaker_count > 0`, `bet_count > 0`), known external mappings
before the shared `oddspapi_match_v1_legacy` matcher, batches of at most five
tournaments, and a frozen exact target manifest. Inferred mappings are not
persisted unless `--persist-mappings` is supplied; conflicts on either mapping
side are rejected without overwrite. Raw snapshot creation uses create-once
identity and normalization is transactional and idempotent.

`--dry-run` performs no database writes and no detailed-odds requests. It uses
a cached fixture board (including the validated legacy board cache when
available) to print the planned target and batch counts.

For every due match, query the existing immutable API-Football T24 observation
first. If it is available and usable, do nothing else for coverage. If it is
missing or unusable, resolve an OddsPapi fixture and request `1xbet` as the
coverage fallback.

Resolution order:

1. Use `ExternalMatchId(provider="oddspapi")` for a known fixture.
2. For an unknown fixture, compare kickoff and normalized home/away identities
   conservatively. Ambiguous or weak candidates remain unmatched. A later
   production collector may persist only a separately audited, high-confidence
   mapping; the validation command never persists mappings.

After trusted matching, retain every board match for observability but make a
detailed target only when the fixture board has `hasOdds == true`. This is a
global endpoint-eligibility prefilter, not proof that `1xbet` has odds. A
`hasOdds == false` match contributes no tournament ID and consumes no detailed
request capacity. Group only tournaments containing eligible uncovered fixtures,
send no more than five tournament IDs per request, and filter every response back to the
frozen fixture-ID/tournament/kickoff target set. Store raw responses before
normalization. Deterministic batch filenames plus JSON validity checks provide
resume behavior; HTTP 429 `retryMs` is honored with a small safety margin. A
failed or partial run never overwrites a successful historical snapshot.

Pinnacle is not in this fallback chain. It is a separate, optional sharp-reference
capture feeding consensus, CLV, and residual research. `1xbet` owns coverage;
Pinnacle owns sharp-reference analysis.

No unattended schedule is enabled by this design. T6, T1, and CLOSE should be
introduced only with explicit scheduling, quota, lateness, and immutability
policies.

## Offline daily report

`report_oddspapi_shadow_coverage` makes no HTTP calls. It writes the deterministic
`report.json` under the shadow cache directory and reports local/API gaps,
mapping provenance, the fallback funnel, the API-Football plus OddsPapi odds-enabled
union, canonical family/line coverage, depth, price-change age, and pre-kickoff timing
violations. This is explicitly the **ODDS-ENABLED SHADOW UNIVERSE**, not a
selectable universe; model readiness, prediction readiness, required-market
availability, and opportunity-policy eligibility remain separate future gates.
Price-change freshness includes mutually exclusive age buckets `0_15m`,
`15m_1h`, `1h_3h`, `3h_6h`, `6h_12h`, `12h_24h`, `24h_48h`, and
`gt_48h`, plus the 20 oldest timestamped canonical quotes for inspection.
The fallback funnel separates `api_football_missing`, `oddspapi_board_matched`,
`oddspapi_board_has_odds`, `oddspapi_board_no_odds`, `detailed_targets`, and
`detailed_returned`. `detailed_availability_gap` contains only eligible
`hasOdds == true` targets absent from cached detailed 1xbet responses;
`hasOdds == false` fixtures are not gaps. Rates are ratios in the range 0–1:
board matches over API-Football gaps, board-has-odds over board matches,
detailed returns over detailed targets, and final returns over API-Football
gaps. When cache-file timestamps exist, the report
includes `fixture_board_fetched_at`, per-batch `batch_fetched_at`, and
`board_to_batch_seconds`; `timestamp_source=cache_file_mtime` makes their existing
filesystem provenance explicit.

OddsPapi raw receipts remain the audit source of truth. If production payloads
contain bookmaker-level `bookmakerChangedAt`, a future migration should evaluate
capturing it as a distinct bookmaker timestamp. This reporting change deliberately
does not add a schema field or replace/remove the existing fixture and outcome
source timestamps.

`report_oddspapi_shadow_missing_targets` is a filesystem-only audit for one
date/bookmaker/snapshot. It reads the frozen `target_manifest.json` and cached
`fixture_board.json` and `batch_NNN.json` responses, prints every missing target
fixture ID, and reports returned/missing counts and IDs per tournament and per
batch. Its fixture-board consistency section records teams, generic odds and
explicit bookmaker availability signals, available provider timestamps, detailed
response presence, and a `hasOdds` true/false by returned/missing cross-tab for
every exact board match. Legacy manifests without `board_matches` are interpreted
using the corrected board semantics without rewriting the frozen manifest or historical raw cache.
It performs no HTTP requests and no database writes.

## Historical validation batches (2026-09-27)

The command derives ranks from recovered 1xbet fixtures; IDs are not embedded in
the algorithm. After a `--dry-run` confirms the frozen manifest, run ranks 6–30:

```bash
python manage.py validate_oddspapi_fallback --date 2026-09-27 --bookmaker 1xbet --start-rank 6 --end-rank 10 --skip-existing
python manage.py validate_oddspapi_fallback --date 2026-09-27 --bookmaker 1xbet --start-rank 11 --end-rank 15 --skip-existing
python manage.py validate_oddspapi_fallback --date 2026-09-27 --bookmaker 1xbet --start-rank 16 --end-rank 20 --skip-existing
python manage.py validate_oddspapi_fallback --date 2026-09-27 --bookmaker 1xbet --start-rank 21 --end-rank 25 --skip-existing
python manage.py validate_oddspapi_fallback --date 2026-09-27 --bookmaker 1xbet --start-rank 26 --end-rank 30 --skip-existing
```
