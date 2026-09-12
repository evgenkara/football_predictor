# BV-002A5 — first-observation fairness, retry cooldown and provenance quarantine

**Final production closure:** [BV-002A CLOSED / BV-002B GO](bv002a_final_closure.md)
(September 12, 2026). The pending gate below is the retained pre-stress assessment.

**Implemented; final production validation pending. BV-002B NO-GO.**
Baseline `6274470`, initially clean worktree. Inspected status, last 15 commits,
A1–A4 documents, collector/client/quota code, diagnostics, models, scheduled
helpers and regression tests. No applicable AGENTS.md in this repository or its
ancestors; the sibling repository's AGENTS.md does not apply. No backfill, push,
Telegram message, snapshot repair or destructive database operation.

Machine evidence: [bv002a5_measurements_20260912.json](bv002a5_measurements_20260912.json).

## Evidence and root cause

The supplied September 12 03:40 UTC run consumed 150 requests: one coverage
request and 149 retries, zero promotions or creations. Backlog stayed 656 while
quota remained 3,505, well above the 500 reserve. Urgent 6–8h pending rose from
1 at 23:40 to 42 at 03:40; 8–12h pending rose from 59 to 242. A 600-request
00:26 run had created 440 observations, 273 available, reducing backlog 897→624.
A local queue/cap problem remained after A4's daily-quota protection: successful
rows terminated, but repeatedly empty early kickoffs occupied the head of the
same queue on every two-hour invocation.

The retained 37-run journal through the 05:40 cycle reconstructs **2,260 retry
attempts/requests across 395 fixtures**, with 100 promotions, 2,126 complete
empty outcomes and 34 errors. Every reconstructed retry used one request.
This is retained journal evidence, not a complete provider attempt history.

| Selected hours to kickoff | Promoted | Still empty | Error | Promotion / attempts |
|---|---:|---:|---:|---:|
| 24–30 | 7 | 206 | 2 | 3.26% |
| 18–24 | 32 | 409 | 3 | 7.21% |
| 12–18 | 38 | 614 | 9 | 5.75% |
| 8–12 | 19 | 620 | 14 | 2.91% |
| 6–8 | 4 | 277 | 6 | 1.39% |

Promotions occur throughout the window, predominantly at 12–24h in this sample.
The data does **not** demonstrate a higher near-kickoff promotion rate. Four
late promotions still justify preserving a bounded late opportunity. Scheduling
selection, league mix, repeated fixtures and missing/crashed manifests prevent
causal interpretation of these percentages.

Retry counts per fixture range from 1 to 12. Twenty-four fixtures had twelve
consecutive recorded empty retries, another 24 had eleven, and 18 had ten.
The 2,126 empty retries supplied no new availability information; retained
snapshot data intentionally cannot show whether other empty-response metadata
changed. The evidence exports every retry's fixture, run timestamp, selected
hours, outcome and request count, plus count and maximum-empty-streak summaries.
Selected hours are not exact HTTP-start hours. Journal completion time is used
as a conservative upper bound for imported last attempts. Earlier missing
history cannot be inferred from a placeholder's original capture timestamp.

All text and compressed logs were searched for provenance mismatch messages.
Recurring failure counts: `1619052:7`, `1620133:5`, `1638796:10`, `1531100:3`,
`1531099:4`, `1530999:4`, `1619091:1`. These 34 logged failures account for the
34 journal errors in the inspected sample; fixture/time evidence remains
available for reconciliation rather than treating all future ValueErrors alike.

## Exact allocation and ordering

Two request classes are fixed from initial snapshot state: absent → first
observation; unavailable → retry. An earlier provider error with no snapshot
still belongs to the absent class. Successful rows, known unsupported coverage,
cooldowns and quarantine require no fixture request.

After coverage discovery, let `C = max_requests - actual coverage requests`.
Reserve `floor(C/4)` for retries and the remainder for first observations. When
`C >= 2`, retries get at least one; with one remaining request, first observations
have priority when both classes exist. Thus C=149 gives **112 first / 37 retry**;
C=599 in the daily job gives **450 first / 149 retry**. These are HTTP request
capacities, not promises of complete fixtures, and every page/transport retry
counts. Daily quota/reserve may stop a run before either share is consumed.

Within each class, order by kickoff, provider fixture ID string, mapping PK.
Choose the earliest head among classes with remaining entitlement; at equal
kickoff choose first observation. Once a class spends its share while the
other has eligible work, service the other. When the other queue is empty,
borrow its unused capacity. This bounds retry pressure while preserving urgent
retries. A far retry cannot beat an urgent first observation. A nearer retry
can precede a first observation until its bounded entitlement is spent.

The per-HTTP guard also enforces the class boundary inside pagination and HTTP
retries. An incomplete fixture at that boundary is deferred and partial pages
are discarded; if the other queue drains, it can restart using borrowed
capacity in the same run. Restarted pages are charged again and cumulative
fixture evidence retains all requests/dispatch ranks. No partial observation is
saved. This uncommon extra cost avoids holding network continuations or adding
page-history storage. There is no idle capacity while eligible work remains,
unless quota, temporal eligibility or transport failure prevents progress.

75/25 is a **first production control policy**, not a fitted optimum: first
observations are losing irreversible opportunities while observed empty retry
yield is low. It protects most capacity without eliminating the 100 observed
promotions. A 50/50 split would reserve too little first-observation capacity
for the demonstrated failure mode. Evaluate the chosen share on scheduled
stress intervals before tuning it.

## Cooldown and durable state

| Current hours to kickoff | Minimum since latest attempt/unfinished intent |
|---|---:|
| [24,30], [18,24) | 6 hours; 8 hours after at least 3 consecutive complete empties |
| [12,18) | 4 hours |
| [8,12) | 2 hours |
| [6,8) | 1 hour |

Eligibility uses the **current** bucket; entering a nearer bucket can shorten
the wait. Equality at expiry is eligible. There is no fixed attempt limit:
repeated empties never permanently disable a valid late retry. Errors and
interrupted attempts receive cooldown too, but reset the consecutive-complete-
empty streak. Success is terminal. The 1h urgent rule does not change the 2h
cron schedule; it permits a nearby daily run when appropriate.

`ApiFootballOddsCollectionState` is one compact row per match for the existing
T24 operation, independent of snapshot content. It stores frozen first selection
kickoff/fixture, first selection time, first confirmed provider attempt, latest
attempt completion, pre-request intent, attempt count, consecutive empties,
coverage support, and persistent quarantine timestamp/reason. Migration 0005
only creates this table. No snapshot columns or old rows are rewritten.

The idempotent `initialize_odds_bv002a5` imports retained journals for previously
untracked matches and quarantines full-audit identity/kickoff conflicts. It never
resets existing metadata. It imported 2,550 manifested records and quarantined
86 anomalous retained snapshots. Unknown legacy retry timing admits one attempt
unless quarantined; original empty capture time is not falsely labeled a last
retry. Production import avoids that cold start for reconstructable fixtures.

An intent is saved before transport; confirmed timestamps/counters are saved
after an actual counted attempt, including failure. A crash between intent and
confirmation remains explicitly uncertain, never asserted to be a proven
provider attempt or a proven never-attempted exit. Use the newest intent or
confirmed timestamp for conservative cooldown. The shared quota ledger remains
the authority for actual request charges. Completed-journal and metadata
counters are not a new transactional provider event ledger. Scheduled helpers'
existing common collection lock remains required; concurrent independent
manual collectors are not a supported way to bypass these controls.

## Quarantine and temporal integrity

Before HTTP, conflicting stored fixture identity, non-unique current mappings,
or kickoff disagreement between frozen selection/snapshot and canonical Match
quarantine the record. Identity conflict remains a hard exclusion; a same-ID
schedule difference is an **unexplained schedule discrepancy**, not an approved
reschedule. Response fixture/date disagreement or transactional provenance
failure still raises a ValueError subtype and records quarantine outside the
rolled-back snapshot transaction. Other malformed responses remain ordinary
errors and are not silently classified as provenance conflicts.

No automatic expiry or clearing exists. Reverting canonical kickoff does not
clear quarantine. Explicit reconciliation must establish identity and schedule
history, review the retained observation and document any release. Clearing
metadata alone will re-quarantine a still-conflicting snapshot on the next run.
This task supplies no automatic repair/release command. `audit_odds` and the A5
audit expose quarantine; `research_odds_candidates()` excludes it. Any future
research extraction must additionally apply the full A3 raw/provenance audit;
this helper is not BV-002B dataset construction or research approval.

The full preflight audit found 76 canonical kickoff discrepancies and 13 raw
kickoff discrepancies, three overlapping: **86 snapshot conflicts**. No current
fixture-identity discrepancy was found. The first live selection additionally
quarantined 15 frozen-journal schedule discrepancies (including 13 absent
fixtures). Stored snapshot kickoff can agree with current Match while disagreeing
with the earlier frozen selection; both timestamps remain inspectable in state.
The evidence includes all cases, not just the seven recurring logged fixtures.

All original successful observations remain immutable and terminal. Successful
acquisition timestamp is actual completion time, with strict pre-kickoff
validation and unchanged raw page/identity checks. Odds selection clamps to the
existing inclusive 6–30h window even if wider CLI arguments are supplied. Each
request is checked again after pacing; a response completing below the 6h lower
boundary is discarded. No post-kickoff promotion, reconstructed historical
capture, future leakage or snapshot kickoff rewrite is introduced.

## Demand and daily impact

Keep **150 per two-hour run**. Twelve cycles still have a shared **1,800/day**
allocation; daily odds retains **600**. Recent 400 + predictions 1,000 + injuries
1,200 + history 2,000 + odds 2,400 = **7,000**, leaving the unchanged **500**
safety margin. Manual verification spends the same daily odds-only allocation,
so its 18 requests reduce later available cycle capacity rather than adding to
the daily ceiling. History cannot borrow protected odds quota.

At 05:52, after support/quarantine/cooldown filtering, the fixed manifest had
501 absent and 127 eligible retry fixtures: a one-page full-clearance demand of
629 requests including coverage, versus 771 without cooldown. This is not a
reason to run 629-request cycles: most first observations have future chances.
After both checks, only **9** currently known absent fixtures project into
07:40's urgent 6–8h bucket and **82** into 09:40's urgent bucket, each below the
112 protected request share. This projection assumes unchanged schedules,
no new discovery, one page, no HTTP retries, and service at the earlier cycle;
it is not proof of adequate future capacity. Do not blindly increase the cap.

For an illustrative perfectly aligned empty fixture first seen at 30h, two-hour
runs can retry at 24, 18, 14, 10, 8 and 6h under the cooldowns, versus every 2h
previously. Actual savings depend on discovery/capture time, class pressure and
success. Unused retry requests can fund first observations within the run; no
higher daily spend is authorized.

## Diagnostics and exit definitions

Run JSON version 3 adds `first_observation_candidates`, `first_observation_attempted`,
`first_observation_deferred`, `retry_deferred`, `retry_skipped_cooldown`,
`retry_skipped_quarantine`, `quarantined_candidates`, `promoted`, `still_empty`,
`provenance_quarantined`, `absent_pending_after`, `retryable_pending_after`,
`urgent_6_8h_after`, `first_observation_budget`, `retry_budget`,
`borrowed_first_to_retry`, and `borrowed_retry_to_first`. Existing retry and
`unattempted_max_requests` counters remain. Deferred counts mean zero fixture
requests with support not explicitly false, including cooldown/quarantine;
partial attempts remain separately inspectable in per-fixture outcomes.

`priority_rank` records initial eligible kickoff order; `dispatch_ranks` records
actual fair dispatch, including a possible partial-fixture restart. Per-fixture
last-attempt/streak fields are selection-time inputs, not updated output state.
Backlog excludes known unsupported and quarantined records. Cooldown empties
remain pending. This separates research exclusions from requestable backlog.

Durable first selections supplement the journal so crash/rotation cannot erase
known absent cohort membership. Exit metrics use frozen selection kickoff and
are mutually exclusive in this order:

- `exited_window_after_provenance_quarantine`: any quarantined exited record.
- Available non-quarantined observations: no failure category.
- `exited_window_with_only_empty_observation`: retained unavailable snapshot.
- `exited_window_attempted_without_snapshot`: confirmed attempt but no snapshot.
- `exited_window_attempt_status_unknown`: unfinished intent, no confirmation.
- `exited_window_unsupported_without_attempt`: known unsupported, no attempt.
- `exited_window_without_first_observation`: no snapshot/attempt/intent and
  no known unsupported classification; this is the serious first-attempt loss.

Cumulative imported counts are not A5-caused losses. Before live verification,
there were **8** reconstructed never-attempted exits, **179** empty-only exits,
and **82** quarantine exits, plus **166** known unsupported exits; zero confirmed
attempt-without-snapshot or uncertain-intent exits. Legacy journal `absent` and
`unavailable` totals remain for compatibility and are not these stricter counts.
Frozen schedules and incomplete pre-A5 logs limit historical reconstruction;
quarantine initialization also includes older anomalous snapshot records. Use
new cohorts and interval deltas for the final gate, not cumulative totals alone.

## Bounded live verification and final gate

Both checks used `scripts/api_football_odds_retry.sh`, its collection lock,
`odds_retry` ledger allocation, the unchanged 500 reserve and 0.35s pacing.
No history or quota-refresh probe ran.

| UTC start | Cap / requests | First / retry attempted | New available | Cooldown skips | Quarantined candidates | Newly quarantined | Quota before → after |
|---|---:|---:|---:|---:|---:|---:|---:|
| 05:52:52 | 13 / 13 | 9 / 3 | 9 | 142 | 22 | 15 | 3355 → 3342 |
| 05:56:13 | 5 / 5 | 3 / 1 | 3 | 145 | 22 | 0 | 3342 → 3337 |

All four retries stayed empty, with no errors or promotions. Nearer retries at
~7.6h received bounded capacity before absent fixtures at ~8.1h; first requests
then continued under the much larger retry queue. The repeat run suppressed the
three prior retries and retained quarantine without another provider request.
The first live record used `retry_skipped_quarantine` for all 22 states; final
code corrects it to **7 unavailable retries** and exposes all 22 separately as
`quarantined_candidates`. The original record is retained unchanged in evidence.

Urgent pending stayed **153** in both short checks (all known first observations
in that urgent bucket had already been served or excluded). These few minutes
are not a production stress interval. Final read-only audits show all **4,175** pre-existing snapshot fingerprints
unchanged (including **2,823** available rows). All **12** new available
observations pass the full audit, with zero new snapshot anomalies and zero
duplicate groups. There are **101** persistent quarantine records after the
15 additional frozen-selection discrepancies. Final exit counts are 7 never
attempted, 179 empty-only, 85 quarantined and 164 unsupported; changes from
initialization include classification of earlier frozen schedules, not recovery
of previously missed provider attempts. The machine evidence retains both
live records and the full comparison.

**Next operational action:** allow the installed **07:40 UTC September 12**
150-request odds-only cycle to run, then inspect its JSONL and repeat after
09:40. Continue through complete eligibility lifetimes on busy schedules.
Export `.venv/bin/python manage.py audit_odds_bv002a5 > /tmp/a5-next.json` for
read-only analysis. Preserve quota ledger, state and journals. Do not trigger
historical collection for validation.

BV-002B remains NO-GO until real quota-enabled stress intervals show controlled
6–8h backlog, continuing first attempts under retry pressure, bounded repeated
empty requests, no recurring never-attempted exits, persistent quarantine,
safe daily spend, and clean new temporal/provenance observations. A1–A4 research
cohort/adequacy requirements also remain in force. Unit tests and the two bounded
checks establish readiness for final production validation, not GO.

## Deployment and tests

Migration 0005 and the idempotent evidence import were applied under the shared
collector lock after tests passed. Existing cron/daily helpers load this code;
no schedule change is needed. A fresh deployment must migrate and run the import
under that lock before collecting. Never delete metadata or rewrite snapshots
to reset cooldown/quarantine.

Use A2's temporary SQLite settings recipe (`bv002a5_test_settings`) and the
A4 safe modules plus `data_collector.tests.test_odds_bv002a5`. Tests block
`requests.sessions.Session.request` globally, use fake transports and never
invoke standalone live-provider scripts. Coverage includes both borrowing
directions, urgency/ties, starvation, pagination boundary accounting, cooldown
expiry/backoff, no fixed limit, immutable success/empty rows, unsupported paths,
identity/schedule/raw conflicts, persistent quarantine and research exclusion,
exit distinctions, migration/import idempotence, local/daily caps and the
post-pacing temporal guard. SQLite does not establish PostgreSQL concurrent
collector behavior. Shell syntax, migration drift and `git diff --check` are
also checked before the single local commit. **112 safe tests passed**, including
22 A5-specific regressions; shell syntax and diff checks passed and there is no
migration drift. No push.
