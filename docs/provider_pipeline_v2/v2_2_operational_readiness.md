# MAGICSCORE Provider Data Pipeline v2.2 — operational readiness

Audit/implementation date: 2026-10-09 (Europe/Kyiv)

Base: `a9e9c27` / branch `provider-pipeline-v2`

Production state: unchanged; no HTTP, quota, main-DB migration, cron or systemd change.

## Decision

The autonomous software path is proven with fake adapters and an isolated
PostgreSQL test database. Production transport remains **NO-GO** until actual
provider policies are entered and one provider at a time completes the explicit
legacy-to-v2 ownership hand-off. Highlightly is **NO-GO**.

## Actual execution graph

`run_provider_pipeline_cycle` is the bounded plan/current-cycle entry point;
shared backlog execution is a separate explicit worker command:

1. `AutonomousCollectionPlanner` reads a bounded, lane-ordered Match window.
2. It evaluates canonical quality and source availability for statistics,
   lineups and events.
3. It requires an active phase-compatible capability, a registered normalizer,
   safe, verified match identity, an enabled endpoint owned by v2 and a known/available
   quota policy.
4. It compares all eligible providers by endpoint cost per expected gain, then
   provider priority; one provider is selected for one gap.
5. It virtually allocates the narrowest available budget (including reserve)
   across the dry-run plan and reports `quota_estimate` by provider.
6. `--commit-plan` creates a persistent deduplicated task. Without this flag the
   whole operation is read-only.
7. `--execute` claims only tasks created by that invocation, with a database
   lease, atomically debits every applicable quota window, invokes the adapter,
   records the response and stores append-only RAW.
8. A successful/partial RAW receipt is replayed immediately through its
   versioned normalizer. Unsafe identity is recorded as rejected.
9. Verified normalized data is materialized into a compact, RAW-free projection.
10. Existing Product Sync automatically includes current accepted/partial
    projections; the integration test verifies the serialized section.

`--execute` requires `--commit-plan`. The command is deliberately not installed
in any timer by this change.

## Phase A findings and closures

| Question | v2.1 fact | v2.2 result |
| --- | --- | --- |
| Who creates `ProviderCollectionTask`? | nobody automatically | bounded autonomous planner; dry-run default |
| How are matches selected? | pre-existing tasks only | live first, nearest prematch, recent completed, then bounded history |
| How are quality/freshness evaluated? | not part of scheduling | canonical statistic pairs/core groups, complete lineup observations, meaningful events, and lane-specific source age |
| How is overlap resolved? | scheduler sorted already-created tasks | one cheapest safe/operational provider per gap; priority breaks ties |
| How is refetch prevented? | permanent task key only | current quality suppresses gaps; active match/capability tasks suppress alternatives; freshness-bucket request keys permit later refresh |
| How does a changed limit apply? | quota manager already read policies dynamically | 7500→100 denies immediately; explicit 100→7500 permits again; headers cannot infer an upgrade |
| Which capabilities are real? | adapter declaration could be mistaken for proof | planning requires endpoint + active phase flags + normalizer + identity + quota + explicit v2 ownership |
| What happens after RAW? | executor stopped | normalize → identity admission → projection now runs in the executor |

No millions-row RAW scan is used. Discovery is bounded by date and match count;
quality reads normalized observations. RAW replay in the executor is limited to
the just-created snapshot.

## Capability matrix

| Provider | Declared transport | Proven v2 normalization/admission | Autonomous state |
| --- | --- | --- | --- |
| API-Football | fixtures, results, statistics, lineups, players, events, standings, odds | statistics, lineups, events; canonical `ExternalMatchId` accepted | guarded as legacy until explicit cutover; Odds M20 stays legacy |
| BSD Football | fixtures, results, statistics, lineups, players, events, standings | statistics, lineups, events; projection requires exact safe **and verified** match link | guarded as legacy; unverified data may remain shadow-only |
| Goal API | fixtures, results, statistics, lineups, players, events, standings, odds | statistics and lineups only | guarded as legacy; events are not eligible because no normalizer is registered |
| Highlightly | placeholder endpoint shapes | none confirmed | disabled/unsupported; planner cannot select it |

Fixtures/results/player data are not claimed as an autonomous product path in
v2.2 merely because an adapter declares them.

## Priority and freshness policy

- live: priority 10; statistics/lineups/events refresh after two minutes;
- nearest prematch: priority 20; lineups refresh after two hours;
- completed within seven days and missing/partial: priority 30;
- stale refresh category: priority 40 where the lane permits a refresh;
- older missing/partial history: priority 50 and only from spendable quota after
  configured reserve.

Complete final data is not repeatedly recollected solely because wall-clock time
advanced. Partial final data remains a justified gap.

## Quota and duplicate safety

All applicable minute/hour/day/rolling policies must pass. Unlimited daily does
not remove shorter boundaries. Missing policies, invalid timezones, exhausted
reserve and cooldown are closed states. A sent request is never refunded.

Dry-run cost is the sum of selected endpoint units and is returned as
`quota_estimate`. The isolated one-unit scenario selected exactly one of two
eligible missing matches and reported `{bsd_football: 1}` without creating a
task. A real provider estimate is intentionally not fabricated: it requires a
staging clone, reviewed identities and contract-derived policies.

`sync_provider_registry --commit` writes every real endpoint with
`collection_owner=legacy` and `legacy_overlap_guard=true`. The autonomous
planner only accepts `collection_owner=v2`. Thus v2 cannot run beside an
unretired legacy collector. The hand-off is an explicit operator action after
the old schedule is stopped and current consumption is reconciled. Cross-source
alternatives are not queued in parallel, and one task cannot be claimed/debited
by two workers.

## End-to-end test evidence

PostgreSQL isolated test DB: **47/47 expected after the final v2.2 addition**
(pipeline v2/v2.2 plus Product Sync suite). The suite covers:

- configured quota 7500 → 100 → 7500;
- unlimited daily with independent minute and rolling constraints;
- economical choice between two providers;
- complete statistics suppression and partial-statistics task creation;
- legacy ownership fail-closed;
- unsafe BSD identity normalization rejection and zero projection;
- two workers racing for one task: one lease and one debit;
- 24 workers against a seven-unit cap: exactly seven reservations;
- 429 persistence, `Retry-After` cooldown and denied restart;
- transport timeout metric/failure persistence and retry state;
- RAW persistence failure blocks refetch while preserving the charged request;
- response-accounting recovery;
- versioned/idempotent RAW replay;
- full fake BSD task → reservation → RAW → canonical normalization → verified
  projection → Product Sync payload.

No test adapter performs network I/O.

## Operations and observability

Automated after an approved schedule is installed:

- bounded discovery, gap detection, priority/provider/quota decision;
- task creation, lease, retry/cooldown handling;
- RAW receipt, normalization, identity rejection, compact projection;
- inclusion in the next existing Product Sync build.

Manual/approval-gated:

- enter signed provider limits, reset timezone, endpoint costs and reserves;
- verify provider match identities (especially BSD);
- stop a legacy collector, reconcile its current-window use, then transfer the
  corresponding endpoint to `collection_owner=v2`;
- install/enable a scheduler only after shadow acceptance;
- run bounded historical projection exports/imports.

Observation points:

- `plan_provider_collection`: current queue/quota eligibility, read-only;
- `run_provider_pipeline_cycle` without flags: discovery and quota-cost dry-run;
- `run_provider_pipeline_cycle --commit-plan --execute`: execute only tasks
  created by that invocation, never unrelated tasks already in the queue;
- `run_provider_queue_worker`: explicitly execute due work from the shared queue;
- `report_provider_pipeline`: quota windows, cooldowns, request errors/429,
  latency, RAW coverage, normalization outcomes and queue state;
- Django admin: policies/windows/reservations/metrics/tasks;
- task `last_error` and checkpoint: reservation, snapshot, normalization and
  projection IDs/status;
- Product Sync report/import validation for current projections.

## Safe staging shadow-run

1. Restore a recent database backup into isolated staging and apply migrations
   there only.
2. Run registry sync in preview; populate contract-derived policies manually.
3. Keep every real endpoint owned by legacy. Run discovery dry-run for a full
   provider reset cycle and review blocked reasons and `quota_estimate`.
4. Validate a stratified BSD identity sample; mark only independently confirmed
   links verified. Leave all other BSD projections excluded.
5. Select one non-odds endpoint. Stop its staging legacy schedule, reconcile
   already-used units into the opening windows, then change only that endpoint
   to `collection_owner=v2`.
6. Run `--commit-plan` without `--execute`; inspect task count, provider choice,
   reserve consumption and duplicates.
7. Execute with fake transport first, then (under separate approval) a minimal
   real staging shadow allowance. Compare reservations to trusted headers and
   provider dashboard totals for one complete reset cycle.
8. Verify normalization distributions, identity rejects and compact Product
   Sync dry-run. Roll back by returning ownership to legacy before restarting
   its single schedule.
9. Repeat endpoint/provider-wise. Do not include API-Football Odds M20.

## Remaining production blockers

1. Actual provider limits, costs, reset zones and shorter rate limits have not
   been supplied from signed contracts/dashboards: **NO-GO**.
2. BSD links are not independently verified at production-admission scale:
   **NO-GO for BSD Product Sync**.
3. Goal API events have no registered normalizer: **NO-GO for that capability**.
4. Highlightly endpoints and normalizers are unconfirmed: **NO-GO**.
5. Legacy consumption is not yet reconciled into v2 quota windows and no
   endpoint ownership hand-off has occurred: **NO-GO for transport**.
6. No v2 timer/service has been installed by design. Production scheduling is a
   separate reviewed deployment action.
