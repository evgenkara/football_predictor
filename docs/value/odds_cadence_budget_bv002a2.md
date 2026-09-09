# BV-002A2 — prospective odds cadence and quota budget

**Verdict: BACKFILL_QUOTA_CONFLICT.** Current production settings do not support a
reliable additional odds run. Propose **A (12h) during backfill**, with historical
`daily_reserve=900`, odds-only `max_requests=450`, `daily_reserve=400`, and a shared
lock. These are reviewable operating proposals, not deployed settings or a promise
of complete retry coverage. After backfill, prefer **B (8h), 700 requests per extra
run, reserve 400**, conditional on reviewing actual retry/quota evidence.

## Scope and evidence

Read-only production inspection on 2026-09-09. Worktree was clean on
`codex-development` at `0c64e2f` (BV-002A1); `git fetch origin` completed.
`.codex/state.json` and `.codex/task.md` do not exist. No provider calls, PostgreSQL
access, production writes, unit changes, deployment or push occurred.

Sources: `systemctl cat` for both unattended units; `systemctl show` for timer
last/next triggers; production `scripts/api_football_unattended.sh` read as text;
current collector/client source; existing BV-002A/BV-002A1 artifacts; production
`logs/api_football_unattended.log`, `.1`, and `.2.gz` through `.6.gz` read without
alteration. Older rotations exist but the last seven complete runs were selected.
The JSON artifact contains source paths, file SHA-256, timestamps, stage attempts,
original metric lines with line numbers, missing fields as null and calculations.
The standalone stdlib parser never imports Django or application services.

## Current timer and window

`OnCalendar=*-*-* 00:20:00 UTC`, `Persistent=true`, `AccuracySec=1min`.
Last trigger: 2026-09-09 03:20:07 EEST; next: 2026-09-10 03:20:00 EEST.
This is approximately once daily. The unit runs the production unattended script
as `karabass`, `Type=oneshot`, `TimeoutStartSec=10h`, `RuntimeMaxSec=10h`.
The commented crontab entries and absence of a separate odds timer are supplied
user-inspection evidence, not a new exhaustive scheduler inventory.

For initial hours-to-kickoff h, a second capture 24 hours later requires both
`6 <= h <= 30` and `6 <= h-24 <= 30`; their intersection is exactly `h=30`.
The inclusive endpoints permit this mathematical singleton, but it is no practical
retry opportunity. Observed BV-002A captures were T-6.27h to T-29.58h; 24 hours
later they are T+17.73h to T-5.58h, all outside the 6–30h window. Actual odds stage
timing follows earlier stages, and scheduler jitter further prevents reliance on
endpoint alignment. Extra empty retries require intra-day odds runs.

## Seven complete runs

September 3 is complete but unsuccessful (`STATUS: 1`): recent sync failed three
times with missing `_has_budget`; its requests/remaining summaries are absent.
Do not interpret those missing values as zero. September 4–9 finish with status 0.

| Date (2026) | Start / finish EEST | Before history: counters | 7500 − pre-history header | History requests | History header depletion | Last remaining |
| --- | --- | --- | --- | --- | --- | --- |
| 09-03 | 03:20:07 / 04:40:05 | missing | 119 | 7000 | 7023 | 358 |
| 09-04 | 03:20:07 / 04:27:33 | 917 | 731 | 6533 | 6719 | 50 |
| 09-05 | 03:20:05 / 04:22:29 | 2208 | 2030 | 5256 | 5434 | 36 |
| 09-06 | 03:20:07 / 04:27:23 | 1795 | 1611 | 5655 | 5839 | 50 |
| 09-07 | 03:20:06 / 04:28:11 | 400 | 216 | 7000 | 7184 | 100 |
| 09-08 | 03:20:07 / 04:25:45 | 468 | 118 | 6983 | 7332 | 50 |
| 09-09 | 03:20:07 / 04:26:51 | 590 | 412 | 6891 | 7069 | 19 |

September 3 has 274 **known** pre-history requests plus unreported recent-sync counts.
The `7500 − header` column is account consumption implied by the last header; it
is not an alternative count of this process’s requests.

### Recent sync

| Date | api_requests | daily_remaining |
| --- | --- | --- |
| 09-03 | missing | missing |
| 09-04 | 29 | 7471 |
| 09-05 | 25 | 7475 |
| 09-06 | 75 | 7425 |
| 09-07 | 68 | 7432 |
| 09-08 | 17 | 7483 |
| 09-09 | 18 | 7482 |

### Predictions

| Date | candidates | created | available | empty | existing_skipped | api_requests | daily_remaining |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 09-03 | 144 | 144 | 144 | 0 | 0 | 145 | 7355 |
| 09-04 | 494 | 493 | 493 | 0 | 1 | 494 | 7162 |
| 09-05 | 1559 | 999 | 999 | 0 | 1 | 1000 | 6661 |
| 09-06 | 1135 | 999 | 999 | 0 | 5 | 1000 | 6609 |
| 09-07 | 174 | 171 | 171 | 0 | 3 | 172 | 7373 |
| 09-08 | 257 | 253 | 253 | 0 | 4 | 254 | 7336 |
| 09-09 | 343 | 331 | 331 | 0 | 12 | 332 | 7325 |

### Injuries

| Date | candidates | created | available | empty | existing_skipped | api_requests | daily_remaining |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 09-03 | 144 | 1 | 1 | 0 | 3 | 2 | 7353 |
| 09-04 | 494 | 13 | 13 | 0 | 0 | 14 | 7148 |
| 09-05 | 1559 | 65 | 65 | 0 | 0 | 66 | 6594 |
| 09-06 | 1135 | 42 | 42 | 0 | 0 | 43 | 6566 |
| 09-07 | 174 | 12 | 12 | 0 | 0 | 13 | 7360 |
| 09-08 | 257 | 13 | 12 | 1 | 1 | 14 | 7493 |
| 09-09 | 343 | 24 | 24 | 0 | 0 | 25 | 7300 |

### Odds

| Date | candidates | created | available | empty | existing_skipped | api_requests | daily_remaining | bookmakers_captured | bet_blocks_captured |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 09-03 | 144 | 126 | 93 | 33 | 0 | 127 | 7381 | 881 | 21957 |
| 09-04 | 494 | 379 | 262 | 117 | 1 | 380 | 6769 | 2501 | 61003 |
| 09-05 | 1559 | 1116 | 694 | 422 | 2 | 1117 | 5470 | 3480 | 107364 |
| 09-06 | 1135 | 676 | 500 | 176 | 5 | 677 | 5889 | 2415 | 76928 |
| 09-07 | 174 | 146 | 113 | 33 | 2 | 147 | 7284 | 575 | 18840 |
| 09-08 | 257 | 182 | 128 | 54 | 3 | 183 | 7382 | 1324 | 33899 |
| 09-09 | 343 | 214 | 154 | 60 | 5 | 215 | 7088 | 1597 | 43279 |

### Historical stop reasons

| Date | Requests | Remaining | Logged reserve | Stop reason |
| --- | --- | --- | --- | --- |
| 09-03 | 7000 | 358 | 50 | max_requests |
| 09-04 | 6533 | 50 | 50 | daily_reserve |
| 09-05 | 5256 | 36 | 50 | daily_reserve |
| 09-06 | 5655 | 50 | 50 | daily_reserve |
| 09-07 | 7000 | 100 | 50 | max_requests |
| 09-08 | 6983 | 50 | 50 | daily_reserve |
| 09-09 | 6891 | 19 | 50 | daily_reserve |

## Quota interpretation

The starting plan budget is **7500/day**, supplied by the user. Daily remaining
values are the primary account evidence; the actual limit header and reset timestamp
are not printed in these logs. Last remaining after history is also the last quota
observation in the pipeline, not a fresh request after normalization/reporting.

Known pre-history totals on the six fully reported days: **400–2208**.
Historical requests: **5256–7000/day**, **45318 total**. Remaining: **19–358**.
History stopped on daily reserve on five days and max requests on two. Therefore
`max_requests=7000` is a ceiling, not a reservation for prospective collection.

Production odds **and historical reserve are 50**, verified in the script and
all seven logs. The worktree has 100 for both. The task's stated 100 is thus a
branch setting, not the measured production setting. Neither 50 nor 100 leaves
usable, reliable headroom for a later job with a meaningful safety reserve.

The headers do not reconcile exactly with local counts:

- September 3 odds remaining increases 7353 → 7381 despite 127 requests.
- September 8 injuries remaining increases 7336 → 7493 despite 14 requests.
- Historical header depletion exceeds its request counter by 23–349/day.
- Reserve 50 was crossed to 36 and 19, an observed maximum undershoot of 31.

These are unresolved observations, not proof of external consumers or a particular
provider reset time. Cached/delayed accounting, account activity or quota resets
cannot be distinguished from these summaries. Do not sum header deltas and local
request counts together. A higher reserve is a cushion, not an account-wide lock or
hard guarantee. Review subsequent logs for header monotonicity and unexplained use.

## Odds cost and retry estimates

Seven days: **2846 requests**, **2839 created**, **1944 available**, **895 empty**.
Daily requests range **127–1117** (mean about 407); empty **33–422** (mean about
128), available **93–694**. The larger BV-002A September 2–9 population is 2843 /
1948 / 895; the difference is four earlier available snapshots. Population totals
are not request totals, and the 895 historical empties are not a current queue.

Every audited odds summary has `requests = created + 1`, consistent with one
coverage request and one odds page per fixture in this sample. The collector
requests all pages, charges HTTP retries to its budget, and discards partial
pagination. Future snapshots or promoted retries can therefore cost multiple
requests. The successful-snapshot terminal rule prevents repeated successful
captures; unsuccessful rows retry only while selected in the window.

For cadence Δ dividing 24h, practical full-window maximum is n=24/Δ attempts,
including the initial attempt. The strict mathematical maximum is n+1 if both
inclusive endpoints align exactly. Late discovery, quota exhaustion, stage delay,
locking skips and successful capture reduce actual attempts.

The following **scenario ranges**, not confidence intervals or hard upper bounds,
use mean empty E≈128 and peak E=422. Persistent-empty extra request proxy is
`E*(n-1) + (n-1)` (one coverage request per added run). It includes retry requests
across all slots, not necessarily only the lightweight runs. Actual retries may be
zero if rows leave the window or succeed early. Earlier capture can create extra
empty attempts for fixtures that were available at the old daily capture; those
and pagination are unmeasured and can exceed this proxy.

| Schedule | EEST starts (first full; rest odds-only) | Practical / exact endpoint max attempts | Persistent-empty extra requests/day, mean–peak proxy | All-odds requests/run, steady-state mean–peak proxy |
| --- | --- | --- | --- | --- |
| A / 12h | 03:20, 15:20 | 2 / 3 | 129–423 | 268–770 |
| B / 8h | 03:20, 11:20, 19:20 | 3 / 4 | 258–846 | 222–655 |
| C / 6h | 03:20, 09:20, 15:20, 21:20 | 4 / 5 | 387–1269 | 199–597 |
| D / 4h | 03:20, 07:20, 11:20, 15:20, 19:20, 23:20 | 6 / 7 | 645–2115 | 176–539 |

The final column includes **new entrants**, using
`ceil((S+(n-1)*E)/n + 1)` with mean S=2839/7 and peak S=1116. It assumes stable
flow and evenly distributed kickoff phase. Real run peaks may be larger, including
when the next day's fixtures enter early. First requests shift between full and
lightweight runs rather than all being additional daily requests. No promotion
rate or intraday phase histogram was measured. C and D increase archive pressure
without evidence of enough additional successful captures; neither is recommended.
No cadence below 4h is proposed.

## Temporary mode: prioritize the unfinished archive

Choose **A**: full at 03:20 EEST, odds-only at 15:20 EEST. Proposed limits:

- Odds-only `max_requests=450`: peak 422 empty fixtures + 1 coverage = 423,
  rounded up to 450. It is a deliberate partial-coverage pilot. New entrants
  compete for this same cap; the collector does not prioritize old empties.
  Its 770 peak steady-state proxy exceeds 450, so busy-day candidates can be missed.
- Odds-only `daily_reserve=400`: round the maximum observed unexplained historical
  depletion/count gap of 349 upward to 400. This is an evidence-informed policy
  buffer, not a statistically validated future bound.
- Historical `daily_reserve=900`: **450 + 400 + 50**. The final 50 rounds the
  observed 31 reserve undershoot upward; under the same undershoot, 869 remains,
  and a full 450-request later run would leave 419, above the 400 guard.
- Keep historical `max_requests=7000`. Raising reserve displaces up to roughly
  850 history requests compared with production reserve 50 (800 versus branch
  reserve 100). Header anomalies and other consumers make this approximate.

Without higher historical reserve, the present 19–358 balance is already below
the proposed odds guard on all seven days. Adding a timer alone cannot work.
The guard initially has no fresh remaining value and can make a first request
before learning quota; do not mistake this for a guaranteed zero-request stop.
Do not infer a replenishment between morning and afternoon from these logs.

## Normal mode: after backfill completes

Prefer **B**, conditional on confirmed archive completion and review of at least
seven full days of retry logs including a weekend. Propose **700 per added run**,
**400 daily reserve**. Peak B per-run proxy is
`ceil((1116+2*422)/3+1)=655`; 700 allows modest rounding headroom while bounding
cost. Two later runs cap at 1400/day. Largest observed pre-history count 2208 +
1400 + 400 = **4008 < 7500**; this conservative addition of later caps to the
old full-pipeline count is an illustrative check, not a future peak guarantee.
Do not repeat any capped command automatically and thereby multiply its budget.

Historical reserve is **not applicable once backfill is inactive**. If reactivated
alongside B, re-audit; the same provisional envelope would require
`2*700+400+50=1850`. Unused quota should not automatically increase frequency.
Collect `retry_candidates`, `retry_attempted`, `retry_promoted`, `retry_still_empty`,
request counts, remaining quota and stop reasons. Require evidence of useful
promotion yield and acceptable missed candidates before reconsidering C.

## Future job and overlap control — design only

The lightweight invocation should run only:

```text
manage.py collect_api_football_odds --hours-min 6 --hours-max 30 --max-requests 450 --daily-reserve 400 --request-interval 0.25
```

Use the existing production Python/working directory when separately approved.
No historical backfill, normalization, injuries, predictions or recent sync in
that job. Keep the canonical candidate window and collector quota/pagination guards.
Schedules above express current EEST; maintain UTC spacing with 00:20/12:20 UTC
for A, 00:20/08:20/16:20 UTC for B. Winter local labels will shift by one hour,
matching the existing UTC timer rather than silently changing its behavior.

There is **no flock in the inspected production script or unit**. Systemd avoids
parallel activation of the same oneshot service but separate services can overlap.
Observed pipelines lasted about 62–80 minutes, although configured limits allow
up to 10h. A's 12h gap helps but does not replace exclusion; B/C can overlap a
slow full run.

Propose one shared advisory `flock`, for example
`/data/projects/football_predictor/logs/api_football_collection.lock`, held over
the entire full-pipeline and odds-only process lifetimes. Both services and manual
collector launches must participate. Full pipeline keeps priority with a bounded
wait within its timeout; odds-only uses nonblocking acquisition and records a
skipped run on contention. No independent automatic whole-job retries. Acquire
before collector work and release by descriptor closure. This requires a future
approved change to both launch paths; locking only the new service is ineffective.
`After=` is ordering, not mutual exclusion; `Conflicts=` could stop active work and
is inappropriate. The lock cannot control consumers outside these launch paths.

## Validation, issues and next safe step

Added a stdlib-only log parser and two deterministic tests covering incomplete
runs, failed attempts with missing counts, normalization-field isolation, progress
versus final historical counts, and increasing quota headers. Both tests executed
and passed; no application imports changed, so BV-002A1 application tests were not
required or run. JSON/arithmetic consistency and `git diff --check` are also checked.
Database/migrations: none. External provider requests: zero. Git fetch was the only
network operation. Architecture remains unchanged; all service design is proposed.

Unrelated issues reported without fixes: September 3 recent-sync failure;
prediction stages reaching 1000 requests on September 5–6 before all candidates;
normalization failures on September 7–9; production reserve drift; unexplained
quota movements. No root cause is claimed from summaries alone.

**Next safe step:** review A / historical 900 / odds 450 / guard 400 and the shared
lock. Then **BV-002A3 — deploy BV-002A1 to production and add the approved
lightweight odds retry timer**, with the approved reserve/locking changes together.
The current configuration remains `BACKFILL_QUOTA_CONFLICT`; this audit does not
authorize deployment. Local commit only: `BV-002A2 audit prospective odds cadence budget`.
