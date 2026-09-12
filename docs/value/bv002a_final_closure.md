# BV-002A final production closure — 2026-09-12

**BV-002A: CLOSED. BV-002B: GO for value research.** No collector redesign,
allocation change, BV-002B implementation, snapshot repair, database mutation,
or push was performed. Baseline: `df2cfc2`; working tree initially clean; no
applicable AGENTS.md in the repository or its ancestors.

Machine evidence: [final closure export](bv002a_final_closure_20260912.json).
This supersedes the pending production decision in the A5 implementation report;
previous evidence files and their contemporaneous NO-GO decisions remain intact.

## Sequence and final policy

| Stage | Root cause / result |
|---|---|
| A1 `a485e0e` | Empty snapshots incorrectly terminated collection; allow prospective empty-to-success promotion, preserving successful snapshots. |
| A2 `05c2330` | Aggregate availability did not prove corrected live retries; reconcile retained provenance, install retries and measure live operations. |
| A3 `141212e` | Reserve stops prevented validation; classify temporal/provenance inconsistencies and distinguish lack of quota from provider availability. |
| A4 `6274470` | Shared daily consumers could exhaust odds capacity; protect prospective odds allocations and expose backlog/exit diagnostics. |
| A5 `df2cfc2` | Repeated empty retries monopolized the local run cap; protect first observations, bound retries, add cooldown and persistent quarantine. |

After coverage requests, first observations receive 75% and retries 25% of
remaining HTTP capacity (149 means 112/37). Either class borrows unused capacity;
ordering within each class is earliest kickoff. Pagination and transport retries
count against both local and shared budgets. Keep 150 requests per two-hour run,
1,800/day for those runs, 600/day for daily odds, and the existing shared quota
ledger. Total planned consumer allocations are 7,000 with a 500 safety reserve;
history cannot borrow protected odds capacity.

Cooldown by current hours to kickoff: 18–30h: 6h (8h after three complete empty
outcomes); 12–18h: 4h; 8–12h: 2h; 6–8h: 1h. No permanent attempt limit.
Identity or unexplained schedule conflicts quarantine persistently, exclude
research use, and suppress fixture HTTP until explicit evidence-based review.
Quarantine does not rewrite observations or assert an approved reschedule.

## Scheduled production evidence

All timestamps UTC on September 12. Each run used exactly 150 requests.

| Start | Backlog before → after | 6–8h after | 8–12h after | First / retry attempts | Promotions | Quota remaining |
|---|---|---:|---:|---:|---:|---:|
| 07:40 | 774 → 695 | 100 | 160 | 112 / 37 | 3 | 3187 |
| 09:40 | 777 → 697 | 48 | 61 | 112 / 37 | 0 | 3037 |
| 11:40 | 749 → 645 | 31 | 6 | 116 / 33 | 2 | 2887 |
| 13:40 | 709 → 617 | 1 | 8 | 148 / 1 | 0 | 2737 |

Urgent 6–8h backlog converged **100 → 48 → 31 → 1** under scheduled load.
Every cycle reduced its fixed-manifest backlog. The last run borrowed unused
retry capacity, skipped 13 cooldown retries and one quarantined retry.
Quota finished 2,237 above the 500 reserve. The 8–12h bucket fluctuated at the
end; neither bucket is claimed permanently cleared. Five promotions demonstrate
continuing retry utility. No extra validation HTTP was requested by this task.

## Exact explanation of 12 → 11

Fixture **1620151**, match **1332881**, durable state **1708**, was first selected
September 11 09:40:01.743913 with frozen kickoff **September 12 14:30 UTC**.
It had no snapshot, provider attempt or unfinished intent and supported coverage.
At 11:40 it was past its frozen 6h lower boundary, so it counted as never attempted.
At **September 12 13:40:02.376167 UTC**, selection detected canonical kickoff
**September 13 18:30 UTC** and recorded `unexplained_schedule_discrepancy`.
The 13:40 journal contains the same fixture, zero requests and outcome `quarantine`.
Because quarantine precedes absence in audit classification, this record moved
from `exited_window_without_first_observation` into
`exited_window_after_provenance_quarantine`. It remained in the frozen exit cohort.
There was no recovered attempt, later snapshot, coverage resolution or deletion.

The other newly quarantined frozen exit, fixture 1606308 (September 12 18:30),
was not yet exited at 11:40; thus quarantine rose 101 → 103 while absence fell
12 → 11. Fixture 1636622 had frozen kickoff 20:00 and only exited after 14:00.

These are **current classifications of cumulative retained selections**, not
monotonic event counters. New classification evidence can reduce a category.
Retain historical run exports and fixture-level classifications; never modify
snapshots to enforce monotonicity. The journal actually records **7 → 11 → 12 → 11**
in the four scheduled runs, so an unchanged net count is not the closure proof.

The four additions at 09:40/11:40 were 1548527, 1551108, 1577523 and 1553870.
They last appeared in the September 11 23:40 journal, absent and unattempted;
none appears in any A5 manifest. Their current canonical kickoffs are September
14 at 16:00, 17:30, 15:00 and 17:00 UTC respectively, instead of frozen September
12 at 15:00, 15:00, 15:00 and 16:00. They are retained legacy schedule-discrepancy
records, not evidence of an eligible A5 request being starved. The exact upstream
cause/time of those schedule changes is not established by this audit.

## Cohort-aware exit gate

Activation is the first actual A5 collection start:
**2026-09-12T05:52:52.742979+00:00**, including both bounded checks and all four
scheduled runs. `--a5-activated-at` supports a different explicit deployment.
Post-A5 means a candidate selected in a retained run since activation, **including
carried backlog**, or a durable first selection since activation. Everything else
remains legacy, even if its frozen exit boundary passes later. Exit eligibility
and existing category precedence are unchanged. New durable selections survive
missing/crashed journal entries; carried pre-A5 selections rely on retained A5
manifests, which must be preserved. This is a validated observed cohort, not a
claim about undiscovered fixtures or complete future eligibility lifetimes.

| Exit category | Supplied audit 13:57 | Fresh audit 14:05:21 | Post-A5 in fresh audit |
|---|---:|---:|---:|
| Without first observation | 11 | 11 | **0** |
| Attempted without snapshot | 0 | 0 | **0** |
| Attempt status unknown | 0 | 0 | **0** |
| Only empty observation | 525 | 525 | 346 |
| Provenance quarantine | 103 | 104 | 26 |
| Unsupported without attempt | 549 | 550 | 375 |

The fresh post-A5 cohort has **1,289 exited records**, including **542 available**.
The legacy cohort has 980 exits, including 537 available and all 11 remaining
never-attempted records. The extra fresh quarantine/unsupported counts result
from crossing the frozen 20:00 kickoff's exit boundary after 14:00; no additional
collector cycle occurred. Both audit vintages remain represented in this report.

The former hard-coded `bv002b_decision=NO-GO` now evaluates the cohort: at least
one exited post-A5 record, zero never-attempted, zero attempted-without-snapshot,
and zero unknown-attempt exits. Its output explicitly scopes that decision to
the first-observation gate; this document supplies the separate production and
integrity sign-off. Empty/provider-unsupported outcomes are not starvation.
Quarantine is a visible exclusion, not successful acquisition.

## Integrity and verification

Read-only PostgreSQL transactions and local journals were used. All **2,823
original successful snapshots remain fingerprint-identical**. Of 4,175 baseline
rows, only three empty placeholders changed: 3804/1546939, 3806/1546993 and
3808/1547086, each with a retained pre-A5 unavailable state and 07:40 promotion.
No baseline row is missing. Current total: 4,675, of which 3,190 are available.
The full raw/provenance audit retains the same **86** anomalous snapshot IDs and
issue sets as A5's baseline, zero new anomalies and zero duplicate groups.
There are 107 persistent quarantine states, including schedule conflicts without
snapshots. No historical anomalies have been relabeled clean.

Successful capture remains actual response completion time; the inclusive 6–30h
window, per-request/post-pacing guards, complete pagination, raw fixture/date
checks, immutable terminal success and strict pre-kickoff checks remain intact.
No reconstructed capture, post-kickoff promotion or temporal leakage was added.

**33 targeted tests passed; 116 broader safe tests passed**, with provider HTTP
globally blocked and isolated in-memory SQLite. Four cohort regressions were
added; one legacy deduplication fixture now uses real ISO timestamps. Migration
drift: none. No shell files changed. `git diff --check` passed. SQLite does not
establish concurrent PostgreSQL collector behavior; collection locking is unchanged.

**Next task: BV-002B — define and freeze the temporally valid, provenance-audited
prospective odds research cohort and value-research protocol.** Report exclusions,
league/bookmaker/market coverage and sample adequacy before estimating value.
GO authorizes that research stage; it does not assert profitability or authorize
betting. No BV-002B implementation is included here.
