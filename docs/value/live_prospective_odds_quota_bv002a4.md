# BV-002A4 — prospective quota arbitration and provenance diagnosis

**BV-002B: NO-GO (2026-09-10).** The implemented policy protects prospective
allocation, but quota-enabled A4 operation and lifetime backlog drainage still
need observation after reset. Two recurring provenance failures remain
unexplained. There is no value/ML implementation, migration, snapshot repair,
backfill verification, push, or task-initiated Telegram message.

Machine-readable evidence: [bv002a4_measurements_20260910.json](bv002a4_measurements_20260910.json).
It includes run budgets/backlogs, both failure cases, all 63 earlier kickoff
cases, the bounded live manifest, and 3,075 complete-row fingerprints.

## Repository and deployment

Baseline `141212e`, clean worktree; last 15 commits inspected. No applicable
AGENTS.md in the repository or its ancestors; `.agents` and `.codex` are empty.
A1/A2/A3 documentation and measurements were read. PostgreSQL audits use
REPEATABLE READ, READ ONLY transactions.

Installed system unit `/etc/systemd/system/football-api-unattended.service`
executes this repository's unattended helper as `karabass`. Its active timer
runs at **00:20 UTC daily**, persistent, with a 10-hour service limit. Installed
user crontab was read back: the only active collection entry is
`40 */2 * * * .../scripts/api_football_odds_retry.sh`, in Europe/Kyiv. Currently
that gives 01:40, 03:40, …, 23:40 UTC (12 cycles/day). DST and missed cron runs
remain operational limitations. No duplicate odds timer was found.

Both helpers source `scripts/api_football_quota_policy.sh` and use
`logs/api_football_collection.lock`. The daily helper waits; odds-only skips a
busy lock. The daily helper now releases the API lock before normalization and
reporting. No timer/crontab installation is needed: their existing paths load
the changed helpers on the next invocation. Legacy scripts with the old
`/home/karabass/football_predictor` path have commented-out cron entries only.

## Previous quota architecture and consumer audit

| Consumer / management command | Cadence | Previous max per run | Previous reserve | Sep 10 observed requests |
|---|---|---:|---:|---:|
| Recent / `sync_api_football_recent` | Daily; -2/+2 days | 400 | 500, internal | 21 |
| Predictions / `collect_api_football_predictions` | Daily; 6–30h | 1,000 | 500 CLI | 158 |
| Injuries / `collect_api_football_injuries` | Daily; 6–30h | 1,200 | 100 | 7 |
| Odds / `collect_api_football_odds` | Daily; 6–30h | 1,200 | 50 | 150 |
| Same odds command, absent + retries | Every 2h; 6–30h | 75 | 100 | 47, 51, 60, 75, 75, 75 |
| History / `collect_api_football_global` | Daily, last API stage | 7,000 | 900 | 6,405 |

All use HTTP retry capability. The daily helper also retries failed commands
up to three times. Before A4, whole-command restarts reset their local request
counters. Predictions checked its CLI reserve between fixtures but did not
assign it to the client's per-HTTP-attempt guard; A4 fixes that assignment.
Its old local max could also overshoot at an HTTP retry boundary.

Recent results/statistics can usually be refreshed later, but discovery of
upcoming fixtures enables all prospective stages. Predictions, injuries, and
odds are time-sensitive point-in-time context; later responses cannot recreate
what the provider offered before kickoff. Injuries and predictions retain their
existing terminal-placeholder semantics. Unavailable odds alone are retryable
while eligible. Historical global data is recoverable and lowest priority.

Other callable consumers, **not actively scheduled here**: `collect_api_football_stats`
(default 40 fixtures; dormant daily script 100), `backfill_api_football` (default
budget 95; dormant mass-backfill script 100), `link_api_football_laliga`,
`audit_api_football_matching`, and standalone `audit_api_football_coverage.py`.
The first four use the shared client; the standalone audit has its own HTTP
transport/cache. Their local limits are not a protected daily allocation.
Telegram control only reads reports/status or captures a screen; it does not
start collectors. Normalization/report/audit_odds commands consume no provider
quota. No dormant consumer or standalone provider test was run.

Nominal old daily caps sum to **11,700**, versus a provider limit of **7,500**.
Three attempts of each full-pipeline stage plus 12 odds cycles permit nominal
**33,300** local-counter requests (plus predictions' retry-boundary overshoot).
Local reserves curtailed actual runs, but did not partition quota between jobs.
The 900 history reserve could not fund 900 retry requests **and** the retry
collector's 100 floor, even assuming perfectly current headers.

Observed aggregate requests today were **7,124**: recent 21 + predictions 158 +
injuries 7 + odds 533 + history 6,405. Remaining **376** agrees with 7,500 minus
7,124. Intermediate headers were optimistic relative to counted traffic:
history reported 900 at its stop, while cumulative counted requests imply 759;
the next 47-request odds cycle reported 712. We cannot establish the provider's
header lag mechanism, but cannot treat an increasing/stale header as a refund.

## New deterministic policy

| Consumer | Daily hard allocation, including retries | Per invocation | Local reserve |
|---|---:|---:|---:|
| Recent | 400 | 400 | 500 + dynamic protection below |
| Predictions | 1,000 | 1,000 | 2,900 |
| Injuries | 1,200 | 1,200 | 2,900 |
| Daily odds | 600 | 600 | 500 |
| Two-hour odds-only cycles | 1,800 combined | 150 | 500 |
| Historical global | 2,000 | 2,000 | 2,300 |
| **Total permitted** | **7,000** | | **500 safety margin** |

The recent/predictions/injuries allocations preserve their previous one-run
caps; no extra budget comes from whole-command retries. Daily odds gets 600,
four times the observed 150, while its former 1,200 cap is reduced to make room
for repeated prospective opportunities. Retry allocation is exactly 12 × 150.
History gets the remaining 2,000; increasing historical speed is not a goal.

The 2,900 early-stage reserve is 2,400 odds + 500 safety. The 2,300 history
reserve is 1,800 future retries + 500 safety, after the daily odds stage. In
addition, the ledger protects **every other odds consumer's unspent allocation**
before every HTTP attempt. Thus history also protects unused daily-odds budget
if that stage failed or the pipeline order changes. Daily odds cannot spend
the retry allocation, and odds-only cannot spend the daily-odds allocation.
The sum of hard allocations leaves enough room for other consumers regardless
of execution order. History cannot borrow unused allocation speculatively.
This deliberately favors simplicity over end-of-day quota utilization.

`data_collector/api_football/quota.py` maintains one small local JSON file,
`logs/api_football_quota.json`, with UTC date, conservative remaining allowance,
and counters per consumer. A short `flock` and atomic file replacement protect
each update. A request is durably debited **before transport**; pages, HTTP
retries, timeouts, and new command processes all consume the same allocation.
Timeouts now also count in the client's existing request/fixture evidence.
Failed requests are never refunded. Provider headers can only lower the shared
remaining allowance. No header, missing header, CLI reserve override, or
whole-command retry can raise the ledger ceiling. Quota stops are normal,
restartable stops in all scheduled collectors, including `consumer_daily_budget`.

First installation without a ledger starts at **zero for that UTC day** rather
than probing unknown quota. This was initialized on September 10, when the last
known provider remainder (376) was already below 500. On September 11 UTC the
ledger automatically resets to 7,500 with zero used counters. Corrupt state or
a future ledger date fails closed. Do not delete/rotate this file or manually
raise its remaining value. Keep it with the operational logs, independent of
text/JSONL rotation. The ledger is an operational budget, not a provider invoice.

Scope: the two scheduled helpers enable the ledger through their environment.
Manual shared-client collectors must source the same policy, select the proper
consumer, and take the same collection lock. Do not run the standalone raw-HTTP
audit or other ungoverned consumers against this allowance. External API-key
users cannot be controlled by a repository-local counter; unexpectedly reduced
provider headers constrain subsequent requests. A machine-wide/distributed
quota service is not justified by the observed single-host deployment.

An ordinary **scenario**, not a forecast: 21 recent + 158 predictions + 7 injuries
+ 150 daily odds + (383/6 × 12 = 766) retry-cycle requests + 2,000 history =
**3,102/day**, leaving **4,398**. The short observed sample understates the busy
backlog's uncapped demand. Worst permitted usage is **7,000/day**, leaving 500;
unused prospective quotas are not silently reassigned to history. Pacing stays
0.25 seconds for daily stages and **0.35 seconds** for odds-only.

## Priority, capacity and backlog

Pending fixtures sort by **canonical kickoff ascending**, then **absent before
unavailable at identical kickoff**, then provider fixture ID and mapping PK.
Successful snapshots are terminal and excluded before requests. Fresh league
coverage classifies the entire pending batch, including the tail after a cap;
unsupported fixtures cost no fixture request. One coverage request still counts.
Each manifest records `priority_rank` to inspect deterministic selection.

Earliest kickoff was already the primary order before A4: it was not arbitrary.
We preserve it because the 6h lower boundary is an irreversible deadline. A
6.1h empty retry precedes a 7h absent fixture, which precedes a 29h fixture.
At equal deadline, an absent fixture gets its first opportunity before another
empty retry. Globally preferring retries would amplify repeated emptiness;
globally preferring absent rows could starve urgent retries. First-empty capture
age is not a last-attempt timestamp, so it is not used as an invented fairness
signal. The **6–30h contract is unchanged**.

The seven quota-enabled journal records (within the supplied recent observation
set) total 533 requests, 294 retries attempted, 12 promotions, 275 still empty,
232 creations, 141 available and 7 failures. Promotion was 12/294 attempts;
this low rate does not justify abandoning last-chance retries.

| UTC run | Candidates | Raw retries / absent | Pending after known coverage, before run | Retry / new fixture requests | 6–8h pending / attempted | Pending after run | Zero-attempt cap backlog |
|---|---:|---:|---:|---:|---:|---:|---:|
| 07:40 | 205 | 42 / 68 | 81 | 41 / 33 | 7 / 7 | 67 | 7 |
| 09:40 | 262 | 55 / 112 | 116 | 54 / 20 | 4 / 4 | 109 | 42 |
| 11:40 | 342 | 63 / 207 | 221 | 63 / 11 | 3 / 3 | 212 | 147 |

Each run also spent one coverage request. Coverage remained unknown for 6, 41,
and 146 tail fixtures under the old early-break implementation. Thus 82, 117,
and 222 requests are conservative single-page estimates to attempt the entire
respective pending batch, not verified provider demand. The urgent subset
needed only 8, 5, and 4 requests including coverage and was actually attempted.
The evidence establishes growing later-window backlog and a capacity ceiling;
it does **not** establish cap-driven loss of those particular urgent fixtures.

A 150 cap can serve the first two representative batches and about 149 fixtures
in the third (before pagination/retries). It cannot promise complete clearance
of busy windows. The 11:40 backlog is predominantly 24–30h, with future chances.
Repeated empties consume 55%, 73%, and 85% of fixture requests in these capped
runs; newly discovered candidates also rose substantially. Both matter, and
larger local caps alone would fail without reallocation away from history.

The JSONL `backlog` object exposes total candidates, terminal successes,
coverage skipped/unknown, before/after absent and retryable pending, attempted
fixtures, zero-attempt max-request backlog, and 6–8/8–12/12–18/18–24/24–30h buckets.
Urgent means **[6,8)** hours, i.e. likely to leave before the next two-hour cycle.
Pending includes errors and unknown coverage; it excludes known unsupported
coverage and terminal success. Before/after compare a fixed run manifest, not
changing clock windows. Promotions remove pending rows; new empty observations
move absent to retryable pending. Partial attempts are distinguishable in the
per-fixture evidence and not counted as zero-attempt cap losses.

`exited_window` deduplicates the latest journal manifest per match and checks
current snapshot success against the frozen selected kickoff. At verification,
**60 known members** had exited without success: **15 absent, 45 unavailable**,
including **10 marked unsupported in their latest manifest**. This is cumulative manifested-cohort
missingness, not proof of quota starvation, a full provider-universe count, or
immutable schedule history. Reschedules and missing/crashed manifests must be
reviewed. No heavy analytics tables or historical attempt reconstruction were
introduced.

## Provenance findings and temporal integrity

All available text logs were searched for provenance mismatch and equivalent
odds ValueError lines. Exactly seven failures identified two fixtures:

| Fixture / Match / Snapshot | Teams; provider season | Stored kickoff UTC | Canonical kickoff UTC | Capture UTC | Failures |
|---|---|---|---|---|---:|
| 1620133 / 636694 / 1276 | Panthers–ASPAC; 20:2026 | Sep 5 15:00 | Sep 10 15:00 | Sep 5 00:30:23.226337 | 5 |
| 1619052 / 636693 / 1275 | 15 de Agosto–Fomboni Club; 12:2026 | Sep 5 15:00 | Sep 11 14:00 | Sep 5 00:30:22.902341 | 2 |

Both remain unavailable. Unique current mappings agree with stored fixture ID;
original raw request parameters identify the same fixture. Original responses
are empty and contain no fixture date/teams. No retained RawMatchData fixture
record exists for either match, and neither provider cache contains those IDs.
Canonical Match.updated_at is September 10 00:20, but is not schedule history.

**Root classification F: unexplained schedule discrepancy.** Reschedule (A)
or canonical change after capture (B) is plausible; evidence does not distinguish
it from earlier ingestion error. No mapping collision (C), stale provider ID
(D), or validator bug (E) was demonstrated. Do not interpret “same fixture ID”
as permission to rewrite kickoff. The existing validator correctly fails closed
with available evidence. Its only change is a detailed exception including
match, stored/current/observed fixture IDs and kickoffs. Legitimate reschedule
promotion is deliberately **not enabled**. A3's 63-case conservative research
exclusion policy remains, with full cases retained in this evidence file.

Successful rows remain immutable and terminal. Actual successful acquisition
time remains `captured_at`; promotion requires a complete response, canonical
and stored provenance agreement, and capture strictly before stored kickoff.
Post-kickoff responses cannot be promoted. Empty retries preserve original raw
response/timestamps; no old capture or kickoff is rewritten. Pagination/raw
provider provenance remains inspectable. New request ordering does not change
snapshot persistence or inject future information into old observations.

## Verification and next gate

Bounded helper invocation at **13:16:19 UTC**, max_requests=5,
initial known remaining=376. Bootstrap ledger was conservatively **0 before /
0 after**; reserve=500. No fresh provider quota reading was taken; 376 is the
11:40 observation, not a newly measured balance.

Result: **416 candidates, 59 terminal, 295 absent pending, 62 retryable pending,
4 urgent pending; 0 requests/retries/promotions/new successes/still-empty/coverage
skips/errors.** Coverage unknown for all 357 pending. Stop=daily_reserve;
max-request stop=false. Backlog **357 → 357**. Priority ranks select earliest
kickoffs correctly in this live manifest; actual A4 request ordering is verified
synthetically only because this run issued no requests.

Read-only audits at **13:06:18 and 13:16:57 UTC**: all **3,075** complete-row
fingerprints match, including **2,089** available snapshots. All **141** retained
post-A2 available observations pass the full audit; zero new anomalies and zero
duplicate groups. These establish current integrity and preservation over the
audit interval, not successful quota-enabled A4 operation.

Tests: **90 passed**, using in-memory SQLite and mocked provider transports.
Includes quota partitioning and history protection, independent daily/retry
budgets, durable caps across clients, conservative headers, timeout/HTTP retry
charging, reset/bootstrap/corruption, shell policy values, deadline ordering and
absent ties, unsupported tail classification, exit deduplication, unchanged
schedule-conflict rejection, plus existing A1 identity/temporal/pagination/
terminal tests and global/recent/Telegram safe suites. Shell syntax checks and
`git diff --check` pass. No standalone provider tests or external requests in
unit tests. PostgreSQL lock concurrency was not load-tested.

Reproduce with A2's temporary SQLite settings recipe and add modules
`data_collector.tests.test_odds_bv002a3` and
`data_collector.tests.test_odds_bv002a4` to its broader safe suite. Read-only
operational refresh: `.venv/bin/python manage.py audit_odds_bv002a4`.

**Remaining operational action:** observe the next UTC reset and subsequent
scheduled cycles through at least a complete 6–30h eligibility lifetime. Check
ledger charges/floors, actual urgent request order, cap/reserve/lock stops,
manifested exits, and backlog by coverage/horizon. Do not run history just to
verify. Preserve the ledger and run manifests. Resolve the two F cases with
provider schedule history, or maintain explicit research exclusions with a
reviewed provenance policy. Require demonstrated protected collection, controlled
missingness, and no temporal leakage before changing BV-002B to GO. Legitimately
empty API odds alone are not a reason to withhold GO.

## Files in the local change

- `scripts/api_football_quota_policy.sh`: inspectable allocations and reserves.
- `scripts/api_football_unattended.sh`: shared policy, consumer selection, history limit, lock release.
- `scripts/api_football_odds_retry.sh`: protected retry allocation and 150-request cap.
- `data_collector/api_football/quota.py`: atomic daily arbitration.
- `data_collector/api_football/client.py`: pre-transport charging and conservative headers.
- `data_collector/api_football/global_collector.py`: normal shared-budget stops.
- `data_collector/api_football/prospective.py`: deterministic ties, full coverage classification, backlog, detailed errors.
- `data_collector/management/commands/collect_api_football_odds.py`: shared quota initialization and exited-window reporting.
- `data_collector/management/commands/collect_api_football_predictions.py`: retry-level reserve and shared-budget stops.
- `data_collector/management/commands/sync_api_football_recent.py`: shared-budget stop handling.
- `data_collector/management/commands/audit_odds_bv002a4.py`: read-only diagnosis export.
- `data_collector/services/odds_diagnostics.py`: backlog and known-cohort exit metrics.
- `data_collector/tests/test_odds_bv002a4.py`: 15 new deterministic regressions.
- `data_collector/tests/test_api_football_prospective.py`: explicit mocked initial quota state.
- `data_collector/tests/test_odds_diagnostics.py`: deployed helper policy expectations.
- `docs/value/live_prospective_odds_quota_bv002a4.md`: this operational report.
- `docs/value/bv002a4_measurements_20260910.json`: measurements and preservation evidence.
