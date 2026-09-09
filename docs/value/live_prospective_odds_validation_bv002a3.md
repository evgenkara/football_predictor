# BV-002A3 — prospective validation and temporal integrity gate

**BV-002B remains NO-GO.** Evidence cutoff: 2026-09-09 15:46:19 UTC.
The quota reset requested for live validation has not occurred. This is a
completed pre-reset audit and a recorded production reserve stop, not a claim
that post-reset retries have been validated. No value calculations, historical
odds backfill, snapshot repairs, request-limit increases, or Telegram messages
were performed. Baseline was clean at `05c2330`; no applicable AGENTS.md exists.

[Machine-readable evidence](bv002a3_measurements_20260909.json) contains every
candidate, all 63 classified inconsistencies, league/season mappings, run
counters, cohort membership, and all 2,843 snapshot fingerprints.

## Deployed scheduler and quota

Read back the installed user crontab and systemd units. The full pipeline runs
at **00:20 UTC daily**, persistent, with one-minute timer accuracy and a ten-hour
runtime limit. Odds-only cron is **40 */2 * * *** in Europe/Kyiv: currently
01:40, 03:40, …, 23:40 UTC. Cron is active. Its journal records dispatch at
15:40:01 UTC and completion at 15:40:02 UTC on September 9. No new daily full
pipeline has run since A2. The last full run was September 9 00:20–01:26 UTC,
before the fix; its historical reserve was still 50. The deployed script now
passes **900** to historical collection; production enforcement of that revised
setting awaits the next daily run.

Both deployed paths open `logs/api_football_collection.lock` on descriptor 9
before collection. The daily path waits on flock; odds-only skips a busy lock.
The descriptor remains inherited by the child collector. Deterministic Linux
flock contention testing executes a copy of the actual helper and proves it
cannot start a collector while that shared lock is held; no production overlap
or lock-busy skip has yet been observed. Other manually invoked commands are
not automatically serialized by these wrappers.

Odds-only retains **max_requests=75, daily_reserve=100, pacing=0.35s**.
Daily odds retains **1,200 / 50 / 0.25s**. The client checks reserve and collector
callbacks before each HTTP attempt, including pages and HTTP response retries;
the prospective callback also checks kickoff. Historical collection uses the
same callback mechanism. Recent sync uses reserve 500, predictions 500, and
injuries 100. No guard bypass was found in these scheduled paths. This is not a
proof of global quota accounting: a new client starts without a provider
remaining value, non-odds stages do not seed from the odds journal, another
consumer may spend quota, and missing headers cannot establish an allowance.
The first request of such a client can occur before remaining is known. The
odds journal reuses known exhausted values only on the same UTC date and fails
closed on malformed JSON. Wrapper CLI overrides and direct manual commands can
change defaults; the deployed schedules supply no overrides. Universal protection
across arbitrary external/manual consumers is therefore **not established**.

The configured direct API endpoint is api-sports.io. Its dashboard subscription
quota resets at **00:00 UTC**, unlike the separately documented RapidAPI billing
cycle. See [provider terms](https://www.api-football.com/terms). The next reset
is September 10 00:00 UTC. No quota-refresh probe or manual collector was run.

### Consumption and backlog

On an ordinary UTC quota day, cron permits **12 × 75 = 900** counted requests.
The daily stage normally adds **1,200**, for **2,100**. Its `run_retry` wrapper
can invoke odds three times on command failure: the configured failure-path
ceiling is therefore **3 × 1,200 + 12 × 75 = 4,500**. These include coverage,
pages, and counted response retries, not just fixture requests. They are ceilings,
not the observed consumption, and quota/reserve/locking can reduce them. Persistent
timer catch-up and unusual restarts require counting actual invocations separately.
Local-time cron also needs DST accounting: with current timezone rules a spring
transition UTC day can contain 13 matching wall-clock slots (975 odds-only;
4,575 combined ceiling before cron daemon DST handling). Do not interpret 900
as a universal daily hard cap enforced by a ledger.

If historical collection stops exactly at 900, only **800** further requests
are spendable above reserve 100, not 900. Upstream prospective stages can already
leave fewer than 900; historical reserve does not replenish quota. At most 74
single-page fixtures fit a 75-request invocation after its one coverage request;
pagination/retries reduce capacity further. With 153 current pending candidates,
three invocations (about four hours from the first to third) are a lower bound
if all are supported, single-page, and complete successfully. Repeated empty
fixtures can consume those slots again because selection is earliest-kickoff
first; there is no fairness guarantee for later fixtures.

At 15:40 UTC, the earliest pending kickoff was 22:00 UTC, only about 20 minutes
from leaving the 6h candidate window. Another run at 17:40 cannot serve those
fixtures. However, today's demonstrated bottleneck is **exhausted quota**, not
75-request saturation. Coverage support is unknown for all pending candidates.
Keep the limits unchanged; persistent backlog and maximum-request starvation
cannot be assessed until quota-enabled run sequences exist.

## Exact live retry evidence

| Metric | A2 manual, 15:00:25 UTC | A3 scheduled, 15:40:02 UTC |
|---|---:|---:|
| Candidates | 189 | 187 |
| Retry candidates | 16 | 15 |
| Successful existing skipped | 34 | 34 |
| Retry attempted / promoted / still empty | 0 / 0 / 0 | 0 / 0 / 0 |
| Created / newly available | 0 / 0 | 0 / 0 |
| API requests / errors | 0 / 0 | 0 / 0 |
| Known remaining before / after | 19 / 19 | 19 / 19 |
| Stop reason | daily_reserve | daily_reserve |

One scheduled run was reserve-stopped; two completed records including the A2
manual run were reserve-stopped. No post-fix provider request has occurred.
The 19 is a retained same-day ceiling, not a fresh provider reading.
Current candidates: **34 terminal + 15 retryable + 138 absent = 187**;
operational pending backlog is **153**, before coverage filtering.

A2 preserved an aggregate of 16 retryable rows, not their IDs. Reconstructing
its final 15:04:02 canonical 6–30h window against the unchanged retained rows
returns exactly 16. All their IDs are exported: **0 promoted, 16 still retained
empty, 15 still in-window, 1 left without success, 0 recorded errors**. None
received a post-fix retry request. The count of empty *retry responses* is zero.
This reconstruction is conditional on canonical history; A2 did not preserve
a full canonical manifest, so it must not be treated as an immutable historical
membership list after future schedule changes or promotions.

## Post-fix cohort and missingness

Cutoff is A2 commit time, **2026-09-09 15:09:22 UTC**. The primary cohort is the
unique matches selected by a corrected, recorded run while their T24 snapshot
is **absent**. Membership, canonical fixture/season/kickoff and selection horizon
are frozen from the first such run. Follow later attempts for those members;
exclude legacy available snapshots and legacy failed placeholders from this
primary metric. Legacy retries remain a separate operational cohort. This is a
run-eligible cohort, not all fixtures in the provider universe or an assertion
of provider coverage. Attempted means at least one counted fixture HTTP request;
coverage discovery alone does not count. Interrupted and errored attempts count
in the attempted denominator and retain separate outcomes.

The small odds-only `candidate_evidence` journal extension records selection,
initial state, coverage eligibility, per-fixture requests, persistence outcome,
and retained counts/capture on completion. It introduces no database tables and
changes no retry or snapshot persistence rules. Season IDs resolve to provider
league/year and league names in the diagnostic. Like the A2 journal, a crash
before append can lose evidence: unmanifested or interrupted runs must be
reconciled before interpreting a cohort as complete. It is not a durable HTTP
attempt ledger. Transport exceptions before a response may not increment the
client's request counter; error outcomes must be inspected separately.

The real 15:40 run captured **138 eligible fixtures across 58 leagues**:

| First selection horizon | Eligible | Created | Available | Unavailable snapshots | No snapshot / not attempted |
|---|---:|---:|---:|---:|---:|
| 6–12h | 6 | 0 | 0 | 0 | 6 |
| 12–18h | 1 | 0 | 0 | 0 | 1 |
| 18–24h | 58 | 0 | 0 | 0 | 58 |
| 24–30h | 73 | 0 | 0 | 0 | 73 |
| Total | 138 | 0 | 0 | 0 | 138 |

Availability among attempted is **undefined (0 attempted)**. Coverage among
run-eligible is **0/138 = 0%**. Bookmaker and bet distributions are empty, not
zero-valued observed odds. Every league/season/horizon group is in the JSON;
all have zero coverage and undefined attempted availability. These fixtures
were processed by scheduler selection and quota guards, but not by provider
requests. There is no provider-observed post-fix cohort yet.

The demonstrated missingness mechanism is administrative quota censoring.
Random/transient provider emptiness, competition concentration, horizon effects,
and structural API support cannot be distinguished with zero calls. Future
coverage=False flags describe provider league/season support at that run, not
proof that every fixture is permanently unsupported. For research, report
unsupported, quota/limit-unattempted, errors, and complete empty responses
separately. Compare repeated outcomes within league and horizon before claiming
missingness is random. No availability target is invented and the legacy 68.5%
aggregate is not used in the gate.

## Kickoff inconsistencies and deterministic policy

All **63** A2 cases are preserved, including **33 available**. The machine file
includes match and provider IDs, stored and canonical kickoff, absolute delta,
availability, capture, stored hours, canonical status/update timestamp, latest
retained provider fixture/status/fetch timestamp when present, raw odds kickoffs
and their separate deltas, original/current issue types, category and reason.

| Classification | Total | Available | Unavailable |
|---|---:|---:|---:|
| A: most consistent with subsequent provider schedule adjustment | 18 | 18 | 0 |
| B: explicit canonical identity/mapping problem | 0 | 0 | 0 |
| C: unexplained with retained evidence | 45 | 15 | 30 |

A requires the earlier raw odds kickoff to agree with stored kickoff and a
later-fetched provider fixture kickoff to agree with current canonical kickoff.
This is evidence consistent with a schedule change, not definitive change history.
B requires explicit identity/mapping disagreement. All other cases remain C;
small deltas alone do not prove A, and reschedules are not called corruption.
Latest fixture records are overwritten during normal ingestion, so fetch times
and Match.updated_at alone cannot establish the time of a schedule change.

| Absolute stored-versus-canonical delta | Cases |
|---|---:|
| <=5 minutes | 11 |
| >5–60 minutes | 18 |
| >1–6 hours | 10 |
| >6–24 hours | 15 |
| >24 hours | 9 |

The first bucket includes ten zero canonical deltas whose anomaly is instead
raw odds kickoff disagreement. All 13 raw kickoff discrepancies are separately
retained; raw deltas include one 38-day discrepancy. Three rows have both issue
types. Canonical-only deltas must not hide the raw problems.

For BV-002B: preserve original snapshot kickoff, capture and successful odds.
Require unique mapping, consistent raw fixture identity, complete pages, internally
consistent counts/hours and capture strictly before stored kickoff. Exclude B
and C from primary research. Flag A as schedule-adjusted and also exclude it
from the initial primary cohort; analyze only in a separate reschedule sensitivity
study with point-in-time schedule evidence. Do not silently substitute canonical
kickoff or re-bucket a historical observation. This conservative rule applies
deterministically without repairing any timestamp.

## Integrity and quality gate

There are **zero newly created/promoted retained observations after A2** and
zero new detected provenance violations. This is vacuous, not an integrity pass
for real new provider data. Duplicate match/label and fixture/label groups are
zero. All 2,843 complete-row SHA-256 fingerprints match between the 15:38 and
15:46 read-only REPEATABLE READ audits, including all 1,948 available rows.
This proves preservation over this audit interval, not pre-A2 immutability.
Future exports provide a baseline for comparing terminal observations; retained
pagination, counts, identity, canonical relationships, capture cutoff and hours
are audited by the existing full raw diagnostic. Any **new provenance violation
is a hard NO-GO**, with later schedule adjustments explicitly flagged for review.

Every condition below is required; none is replaced by historical availability:

1. **Missing:** real quota-enabled post-fix provider calls and before/after quota
   evidence. Observe the next reset and production run; do not launch the full
   historical pipeline for validation.
2. **Missing:** production empty retries and successful same-row promotions,
   plus terminal skips afterward. Synthetic tests are supporting evidence only.
3. **Missing:** nonempty new-data sample passing full provenance/temporal checks
   and repeated terminal fingerprint comparisons. Current violations: zero;
   current new-data sample: zero.
4. **Missing:** run sequences through full 6–30h candidate lifetimes showing
   backlog drains without recurring budget starvation or quota-driven losses.
   Capture request/page demand and limit/reserve/lock stops. Only raise limits
   if quota-enabled evidence identifies 75 as the bottleneck.
5. **Missing:** observed missingness by intended research league and horizon,
   separating unsupported coverage, administrative censoring, errors and empty
   odds; define exclusions/stratification before modeling selection bias.
6. **Satisfied:** deterministic kickoff inconsistency policy and all 63 cases
   documented without historical rewrites.
7. **Missing:** enough real samples for the proposed research scope, including
   completed eligibility windows and repeated observations across relevant
   league/horizon strata. Sample adequacy must be justified from observed counts
   and uncertainty before GO; zero attempts cannot qualify. No arbitrary
   availability percentage or legacy-failure equivalence is permitted.

## Reproduction and validation

Read-only diagnostic (no HTTP); save subsequent exports under a new timestamp
rather than overwriting the committed evidence:

```bash
.venv/bin/python manage.py audit_odds_bv002a3 > /tmp/bv002a3-next.json
```

The JSON's `review` section records this task's scheduler inspection and
before/after comparison; it is a contemporaneous review annotation, not emitted
by the database diagnostic. Re-run installed crontab/systemd/log inspection
when updating it. Do not treat future exports with absent candidate manifests
as zero eligible fixtures; inspect `unmanifested_runs`.

Use the temporary SQLite settings recipe in A2 with the module name
`bv002a3_test_settings`. Targeted modules: prospective, odds diagnostics, and
`test_odds_bv002a3`: **42 passed**. Broader safe suite adds global collector,
recent sync and `tests.safe.test_telegram_control`: **75 passed**. All provider
transports are mocked; no live HTTP tests or generic discovery of standalone
provider scripts. Tests cover promotion/terminal evidence, zero-request reserve
selection, cohort retry deduplication and legacy exclusion, classification and
bucket boundaries, and Linux lock contention. Shell syntax checks for both
scheduled helpers and `git diff --check` pass. PostgreSQL concurrency scheduling
was not load-tested. One clean local commit; no push.
