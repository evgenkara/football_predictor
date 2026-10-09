# Provider Data Pipeline v2 — Phase A audit

Audit date: 2026-10-09 (Europe/Kyiv)
Implementation base: web release `1d25238a7c39a1760bac5a60bb7eb130bd6c96e4`
Working branch: `provider-pipeline-v2`
Production changes: none

## Safety and source reconciliation

The primary worktree was at `03cb1e5` (`web-foundation-v1`) and contained a
large unrelated dirty working tree. `provider_data/` was entirely untracked,
although migrations 0001–0006 were already applied to the local PostgreSQL
database and the app was enabled by an uncommitted settings change. No source,
RAW payload, or secret was deleted or overwritten.

Implementation therefore uses a separate worktree rooted at the deployed web
release. Only the reviewed `provider_data` Python sources and migrations were
copied. Bytecode, `.env`, caches, artifacts, and provider RAW files were
excluded. The release already contains Product 2/static/TikTok changes absent
from the older local branch, so basing the work on the release avoids reverting
the live web line. The active worktree, production, cron, and systemd units were
not modified.

## Existing data model

The untracked app is a useful foundation and must be evolved, not replaced:

- dynamic `Provider` and `ProviderCapability` registry;
- logical `ProviderFetchRun` executions;
- append-only `ProviderRawSnapshot` with payload/hash/sanitized headers and a
  separate mutable `ProviderSnapshotProcessing` row;
- generic `ProviderEntityLink` identity graph plus specialized verified
  `ProviderMatchLink`, resolution audit, and extra identifier namespaces;
- capability-level semantic observations and coverage ledger;
- versioned normalized match-statistics, lineup/player, and player-performance
  observations;
- filesystem gzip RAW support for large HTML payloads, loaded in a streaming
  manner;
- a field-level `MatchStatisticsRouter`, currently hard-coded to
  API-Football then GOAL.

The canonical `football` app still owns matches, external IDs,
`RawMatchData`, and API-Football `MatchStatistics`. Its RAW table is mutable per
`(match, provider, data_type)`, so it is legacy storage rather than the new
append-only receipt ledger. Product Sync exports the canonical football and
prediction sections; it does not yet export provider projections.

## Collector and adapter inventory

| Provider/path | Current implementation | RAW/normalization | Important gap |
|---|---|---|---|
| API-Football | `data_collector/api_football/client.py`, global/recent/stats/predictions/injuries/odds commands | canonical football RAW/statistics plus specialized prediction/odds tables | local daily JSON ledger covers only consumers that opt into its environment variables; no shared minute/hour/rolling budget or database-wide arbitration |
| BSD Football | thin urllib client plus catalog, enrichment and quota-backfill commands | 29,552 append-only snapshots; rich capability markers; identity graph | commands own endpoint sequencing and quota parsing; team stats/lineups/events are not normalized into all canonical observation types |
| GOAL API | thin bearer-token urllib client; fixture/detail collectors | 260 snapshots; v3 team-stat and v1 lineup normalizers | retry/cooldown/quota behavior remains command-specific |
| Highlightly | two standalone audit scripts only | no `provider_data` snapshots or normalizer | scripts load credentials themselves and are not an adapter/collector |
| J.League official/open data | official HTML and SFMS02 collectors/normalizers | 2,372 snapshots; 2,363 stats and lineup observations | provider-specific paths bypass a common request contract |
| Promiedos | fixtures and game-center collectors; active cycle timer | 116 snapshots | no central quota/rate policy |
| Saudi SPL fantasy | fixture/player/live collectors; active cycle timer | 99 snapshots | no central quota/rate policy |

Other registered but currently empty providers include Football-Data.org,
TheSportsDB, K League, Finland Taso, Netsumiru and odds sources. Registry rows
therefore cannot be treated as proof of an operational adapter.

## Scheduling and quota topology

Read-only inspection found these active request-producing schedules:

- `football-api-unattended.timer`: daily at 00:20 UTC;
- `magicscore-match-center-sync.timer`: every two minutes, up to 40 requests;
- `magicscore-m20-odds.timer`: every 30 minutes;
- user cron: API-Football odds retry hourly and late odds hourly;
- `magicscore-provider-promiedos.timer`: every four hours, max 30 requests;
- `magicscore-provider-saudi.timer`: every six hours.

The API-Football shell paths coordinate some work with a file lock and a JSON
daily ledger. The match-center and other legacy entry points are not proven to
reserve from the same atomic budget. Consequently the central manager must be
introduced as a legacy-compatible gate before any schedule is switched. The
current ledger assumes a 7,500/day plan and rejects configured allocations over
7,000; it can only lower observed remaining quota, has no rolling windows, and
cannot safely represent an unknown limit or an unlimited daily plan that still
has shorter rate limits.

No timer, cron entry, quota, or service file was changed during this audit.

## Baseline coverage (read-only local PostgreSQL)

The local database contains:

- API-Football normalized statistics: 913,327 matches;
- API-Football lineups: 1,503,366 matches;
- GOAL normalized statistics: 108 matches, including 76 without API-Football
  statistics;
- GOAL normalized lineups: 91 matches, including 72 without API-Football
  lineups;
- J.League normalized statistics: 2,363 matches, including 2,362 without
  API-Football statistics;
- J.League normalized lineups: 2,363 matches, all overlapping API-Football
  lineup presence;
- BSD successful RAW capability receipts: 7,572 team statistics, 4,193
  lineups, 5,065 events and 6,892 player-stat responses; these are not yet a
  routed canonical coverage gain;
- Highlightly: zero stored receipts and zero normalized coverage.

These figures are a pre-migration baseline, not a claim of causally usable
model coverage. Final Phase E measurements must use verified match identity,
normalizer version, quality gates and an as-of timestamp.

## Architecture decision

Phase B will add configuration-backed endpoint policies and quota windows to
the existing provider registry. Reservations will be database transactions
with row locking and idempotency keys. Unknown quota is closed by default;
trusted response headers may only reduce an active budget immediately, while
increases require an explicit configured plan/reset signal. An unlimited daily
window is represented independently from minute/hour/rolling limits.

Adapters will expose declarative capabilities/endpoints/costs and a transport
result contract. The scheduler will plan requests without knowing provider
classes, rank them by live criticality, freshness, missing capability,
expected gain and cost, and persist leases/checkpoints. Dry-run planning makes
no reservation and no HTTP call. Legacy collectors will initially use the same
reservation service without changing their schedules, preventing double spend
before cutover.

Phase C will normalize/replay stored RAW through a registry of versioned
normalizers. Routing will become capability- and policy-driven, with verified
identity and provenance per selected value. Phase D will export compact,
validated provider projections separately from RAW and preserve source and
availability timestamps. Phase E will run mocked concurrency/quota transitions,
shadow comparison, quantitative verified coverage, and rollback rehearsal.

## Risks and operator actions

1. Keep existing schedules unchanged until the legacy gates are deployed and
   their accounting reconciles with the old JSON ledger.
2. Configure real provider limits/reset zones in admin or configuration; do
   not infer a plan upgrade merely from missing or larger headers.
3. Allocate a separate PostgreSQL test database for migrations/concurrency
   tests and a temporary RAW root.
4. Review and approve any later systemd/cron cutover separately.
5. Preserve the external `/data/magicscore/provider_raw` archive and include it
   in backup policy; it is intentionally absent from Git and Product Sync.
