# API-Football historical archive closure

Decision: **API-FOOTBALL HISTORICAL ARCHIVE CLOSED — LIVE/RESEARCH MODE ACTIVE**.
Policy: `api-football-archive-closure-v1`. Completion was persisted at
**2026-09-13 00:36:27.010305 UTC**. This closes historical traversal and stored
fixture-block acquisition; it does not assert that every match has useful
statistics, lineups, players or xG.

The deep database audit is dated 2026-09-13 06:48:37 UTC; a subsequent compact
audit at 07:09:17 UTC also returned CLOSED. The committed
[measurements](api_football_archive_closure_measurements_20260913.json) retain
counts, classifications, budget policy, log reconciliation, checks and evidence
hashes. All production database work for this closure was read-only. No provider
requests, actual repairs, identity corrections or migrations were performed.

## Completion invariant and durability

Cursor `api_football_global_history_v1` has start `2008-06-07`, end `2026-08-29`,
`dates_completed=6658`, `phase=complete`, `current_fixture_ids=[]`, a durable
`completed_at`, and no `last_error`. The inclusive date count is exactly 6,658.

Discovery traverses UTC dates backwards. A date advances only after every
fixture ID discovered for that date has a stored fixture raw block. The detail
batch is atomic; missing response IDs or remaining pending IDs prevent date
advancement. After finishing June 7, decrementing one day produces
**`next_date=2008-06-06`**. This is the exact completion sentinel, not an
unprocessed archive day. Completion now validates both this exact sentinel and
the full day count before clearing state; an unfinished block cannot be erased
by marking COMPLETE.

Formal closure additionally requires no missing historical raw blocks and no
historical normalization errors. The live audit finds all five block types for
every one of the 1,483,830 currently stored API identities whose canonical UTC
kickoff is in the archive range. There is no resumable fixture block, partial
historical batch or known missing historical endpoint block.

`collect_api_football_global` now returns from a valid completed cursor before
constructing a provider client or changing any cursor field. In LIVE/RESEARCH it
rejects cursor reset, missing cursors and incomplete cursors without bootstrapping
a new scan. The collector also protects direct repeated COMPLETE invocations.
Two executions of the exact scheduled historical command against the production
DB, inside a READ ONLY transaction with HTTP and client construction blocked,
returned zero requests and left every cursor field unchanged. These were checks
of the historical stage, not two executions of the whole unattended pipeline.

The legacy `backfill_api_football` command is also disabled by the same policy;
its code and old shell wrapper remain available for inspection. An accidentally
re-enabled old cron line cannot bypass REPAIR_ONLY via that command.

## Counter reconciliation

| Counter | Value | Unit |
|---|---:|---|
| Cursor fixtures discovered | 1,483,845 | Cumulative fixture IDs returned/processed by per-date historical discovery |
| Cursor detailed saved | 1,482,839 | Fixture members successfully written by historical detail batches |
| Cursor detail batches | 76,995 | Completed detail batches, not individual fixtures |
| Cursor API requests | 83,653 | Historical collector request counter, not raw block count |
| API match links | 1,493,432 | Current stored identities; also 1,493,432 distinct internal matches |
| Each raw type | 1,491,407 | Stored envelopes, across historical and recent collection |

The **1,006** discovered-minus-saved difference is fully classified as fixtures
whose raw fixture was already present, so the historical collector did not write
them again:

| Discovery date | Discovered | Historical writes | Already present |
|---|---:|---:|---:|
| 2026-08-29 | 1,365 | 780 before retained logs + 9 on resume | **576** |
| 2026-08-28 | 441 | 11 | **430** |
| Total reuse | | | **1,006** |

The first retained unattended run starts with `Details pending: 9/1365`, then
finishes August 29. Its counter delta proves the earlier 780 writes. August 28
has `Details pending: 11/441`. The preceding recent-sync stage reports 430 saved
details. This is already-stored reuse, not 1,006 unavailable responses, failed
requests or intentionally abandoned fixtures. Per-date fixture ID lists were
not retained after completion, so this establishes the exact counter/category
reconciliation, not an enumerated list of those 1,006 identities.

Each raw type is **1,483,830 in-range + 7,577 post-range = 1,491,407**.
Therefore raw rows exceed historical detail writes by **8,568 = 991 + 7,577**.
The 991 is the difference between current in-range objects and cumulative
historical detail writes. Discovery events exceed current in-range objects by
15 (1,483,845 − 1,483,830). The original discovery ID history is unavailable;
we cannot assign those 15 to repeated visibility versus later kickoff/identity
changes. These are different units. There are zero missing current in-range raw
blocks, and this attribution limit is not evidence of 15 missing fixtures.

The collector creates fixture/event/statistics/lineups/players envelopes from
one combined fixture-detail response. Equal raw counts do **not** mean five
separate HTTP requests per match or five populated source data types. Missing or
empty subresource arrays become empty envelopes; those envelopes cannot now
separate an omitted source key from an explicitly empty source array.

### Retained-log semantics

The naive `discovered=15,338,787` aggregate counted repeated cumulative health
headlines along with discovery events. The stage-aware parser counts only a
`Fixtures discovered` line associated with `DISCOVERY <date>`:

- Actual logged discovery events: **1,462,633**; unlogged counter increments:
  **21,212**; total **1,483,845**.
- Logged fixture saves: **1,462,267**; unlogged increments: **20,572**;
  total **1,482,839**. A saved count is a batch-member count, not a request.
- Unique explicit `DATE COMPLETE` lines: **6,627**, with no duplicate completion
  dates. Another **31 days**, 2023-09-09 through 2023-10-09, are accounted for by
  successive durable run summaries; their individual completion lines were not
  retained. The earlier manual prefix completed zero days.
- `Details pending` occurs **6,640** times, including resumes; it is a log-line
  count, not the number of HTTP detail calls. Its **5,306** already-present sum
  includes **4,300** historical writes revisited on resumed blocks plus the
  **1,006** reuse above. It is not a lost-fixture counter.
- The unlogged increments consist of the initial 1,365 discovered / 780 saved /
  39 batches, and an intervening 19,847 discovered / 19,792 saved / 1,003 batches /
  31 completed days. The intervening discovery/save delta reflects pending work
  changing from 68 to 123, not another reuse category.

The frozen retained logs contain no unresolved historical missing-ID/batch
failure. Three logged tracebacks belong to the earlier **recent-sync**
`_has_budget` defect fixed before this task, not historical batch failures. We
cannot claim a complete all-time request-error ledger from rotated logs.
Completion, empty cursor state and the independent DB block audit establish
that no known historical failure remains pending.

## Historical scope versus live gaps

| Current canonical kickoff scope | API links | Missing fixture envelope | Missing blocks across five types |
|---|---:|---:|---:|
| 2008-06-07 through 2026-08-29 UTC | 1,483,830 | **0** | **0** |
| After archive end | 9,602 | **2,025** | **10,125** |

The 2,025 post-archive cases have stored statuses: scheduled 1,845; postponed
105; live 54; awarded 9; cancelled 7; abandoned 5. None is currently marked
finished. Their dates range from August 30 through September 15. Some have past
kickoffs or stale live/scheduled statuses: they are not all future matches.
They belong to live/recent reconciliation, not historical archive repair, and
are not counted as historical gaps.

## Normalization and source availability

The statistics statuses reconcile exactly:
**908,535 success + 582,869 empty + 3 errors = 1,491,407**; pending count is zero.
There are 33,445 normalized rows with both xG values and 875,090 without both.
No xG or other missing statistics were fabricated.

A success status alone is not useful feature coverage: **714,694** normalized
rows have every mapped metric NULL, leaving **193,841** with at least one mapped
metric. Of the all-NULL rows, 714,676 have no source statistic entries. All 18
remaining source rows were inspected; every statistic value is NULL. This is
missing source information, not a deterministic parser defect to repair here.

| Stored envelope | Empty response arrays (all dates) |
|---|---:|
| Fixture | 0 |
| Event | 498,075 |
| Statistics | 582,869 |
| Lineups | 716,402 |
| Players | 1,332,787 |

No non-array/missing envelope `response` was found in the deep scan. Empty
coverage is retained as source absence, not retried across the archive merely
to obtain a nonempty answer.

All three errors are **IDENTITY_CONFLICT**, each after three normalization
attempts, all **outside the archive**. Each raises
`RuntimeError: Could not map statistics blocks to home/away teams`; both raw
team statistics arrays are empty.

| Match / API fixture / raw statistics ID | Kickoff UTC | Conflicting provider team identity |
|---|---|---|
| 5001 / 1610294 / 623599 | 2026-08-30 13:30 | Away: canonical Borussia Neunkirchen **14642**, raw Neunkirchen-Seelscheid **28348** |
| 638001 / 1590683 / 4815930 | 2026-09-06 16:00 | Home: canonical Tire 2021 FK **24604**, raw Gaziemirspor **28388** |
| 965747 / 1637317 / 6645330 | 2026-09-09 13:00 | Away: canonical Galatasaray U18 **23031**, raw Galatasaray U19 **7900** |

Disposition: retain all three errors for a separate manual identity audit. No
ambiguous provider data, canonical teams, age groups or scores were silently
repaired. No deterministic normalizer bug was found. These post-archive identity
issues and the live status gaps remain visible independently of archive closure.

## Permanent quota policy

Provider cap remains **7,500 per UTC day**, global safety floor **500**. The
shared ledger retains every existing debit, including 1,398 historical requests
made before completion on September 13. No reset, refund or reseed accompanied
the transition.

| Consumer/capacity | Previous BACKFILL maximum/day | LIVE/RESEARCH maximum/day |
|---|---:|---:|
| Recent sync | 400 | 400 |
| Predictions | 1,000 | 1,000 |
| Injuries | 1,200 | 1,200 |
| Daily odds | 600 | 600 |
| Odds-only cycles, 12 × 150 | 1,800 | 1,800 |
| Routine historical backfill | 2,000 | **0** |
| Explicit historical repair | Within backfill allocation | **100**, residual only |
| Total request allocations | 7,000 | **5,100** |
| Global safety reserve | 500 | **500** |
| Unallocated usable capacity | 0 | **1,900** |
| Provider limit | 7,500 | **7,500** |

These are ceilings, not consumption targets. Live caps sum to 5,000; expected
repair usage is currently zero because the known historical backlog is zero.
Requests, pagination and retries share the same daily ledger. Existing A5 odds
protection is unchanged. Repairs additionally protect **all unspent live caps**
plus 500; they receive only residual capacity and never reserve their own 100
away from live consumers. A day may use substantially less than 5,100 requests.

### Odds evidence: retain 150/run

At 2026-09-13 05:40 UTC, the odds-only run used **144 requests** and completed:
11 eligible absent observations before, **0 afterward**; 11 first attempts and
132 retry attempts (requests and fixture attempts differ). The remaining 181
eligible cases were retries: 67 at 6–8h, 71 at 8–12h, 35 at 12–18h and 8 at
24–30h. There were 49 cooldown skips, 16 quarantine candidates and 55 deferred
retries. Provider daily remaining was **4,469**. The run's exit audit reported
zero post-A5 fixtures exiting without a first observation.

The 236 raw first-observation candidates include unsupported coverage and must
not be confused with the eligible backlog; four first candidates were deferred.
The previous 03:40 run used its 150 cap with eligible absent backlog zero after
processing. At 23:40 on September 12 the retry consumer's daily cap left 27
eligible absent fixtures; the following daily odds stage cleared them. The
recent pattern supports retaining **150/run, 1,800/day**, not a guarantee of
future adequacy. Reassess if urgent eligible first-observation backlog persists
or eligible fixtures leave the window without an observation. Retry count alone
is not a reason to increase the cap.

## Repair-only interface and scheduling

Read-only audit (local DB and quota ledger; no provider HTTP):

```sh
.venv/bin/python manage.py audit_api_football_archive --output logs/api_football_archive_closure.json
# Optional infrequent source-availability scan and retained-log reconciliation:
.venv/bin/python manage.py audit_api_football_archive --deep \
  --logs-dir research/output/archive_closure/source_logs \
  --output research/output/archive_closure/review.json
```

Explicit repair first produces a local plan. Supply a JSON list of **1–200 known
API fixture IDs**, drawn from audited missing historical blocks:

```sh
.venv/bin/python manage.py repair_api_football_archive --fixture-ids-file /path/to/known_gaps.json
# Only when intentionally performing those known repairs:
.venv/bin/python manage.py repair_api_football_archive --fixture-ids-file /path/to/known_gaps.json \
  --execute --max-requests 20
```

Repair rejects unknown, out-of-range or ambiguous identities. It validates the
exact response IDs, canonical team provider IDs and timezone-aware kickoff,
then atomically creates only missing envelopes. Existing raw rows and canonical
matches are never overwritten. Empty existing envelopes are not missing blocks.
No discovery, archive cursor advancement or historical-counter updates occur.
The request maximum is 1–100 per invocation and at most 100 total per day,
including retries, subject to residual quota and the shared collection lock.
A pause is resumed by re-planning the same explicit ID file. Attempts and
completed IDs are recorded in `logs/api_football_archive_repairs.jsonl`.
Identity conflicts require separate reconciliation, not a blind refetch.

The existing `football-api-unattended.timer` is active at **00:20 UTC daily**
(`Persistent=true`); its service runs the `/data` unattended script. The next
verified timer firing is September 14 at 00:20 UTC. The script replaces its
historical network stage with the completed-cursor check and writes the compact
archive report after normalization, after releasing the collection lock.
No new timer/cron entry was installed. Odds-only cron and B2 monitoring remain
unchanged.

The observed `/home/karabass/football_predictor/scripts/api_football_mass_backfill.sh`
cron line begins `#10 7 ...`: it is **commented**, not active. `/home/karabass/football_predictor`
is a symlink to `/data/projects/football_predictor`, not a second checkout. The
crontab and legacy wrapper were preserved without modifications.

Health/Telegram report builders now expose COMPLETE, REPAIR_ONLY, LIVE_RESEARCH,
actual backfill/repair requests today, and an audit-dated repair backlog. They
omit the completed archive's misleading days-remaining line. September 13
correctly continues to show 1,398 pre-completion requests; the completed stage
adds zero. Future days report zero routine backfill requests. No Telegram
message was sent by this task.

## Verification and evidence retention

Deterministic checks cover exact completion boundaries, pending-block protection,
repeated no-op execution, disabled reset/bootstrap/legacy backfill, explicit
repair with immutable existing rows, identity rejection, quota ceilings and
reserve/live protection, report reconciliation, and log headline exclusion.
The final test results are recorded in the measurements alongside migration,
shell syntax and diff checks.

To reproduce the broader safe suite, use an isolated SQLite database and block
HTTP before the test runner (no production database creation or mutation):

```sh
.venv/bin/python - <<'PY'
import os
from unittest.mock import patch
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings'
from django.conf import settings
settings.DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
settings.PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
import django
django.setup()
from django.core.management import call_command
modules = ['data_collector.tests.' + name for name in (
    'test_api_football_prospective', 'test_odds_diagnostics', 'test_api_football_global',
    'test_api_football_recent', 'test_odds_bv002a3', 'test_odds_bv002a4', 'test_odds_bv002a5',
    'test_archive_closure', 'test_value_research_cohort', 'test_value_research_readiness',
    'test_historical_markets')]
with patch('requests.sessions.Session.request', side_effect=AssertionError('No HTTP')), \
     patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('No HTTP')):
    call_command('test', *modules, 'tests.safe.test_telegram_control', interactive=False)
    call_command('makemigrations', check=True, dry_run=True)
PY
bash -n scripts/api_football_quota_policy.sh scripts/api_football_unattended.sh scripts/api_football_odds_retry.sh
git diff --check
```

Large probes and frozen source logs remain ignored under
`research/output/archive_closure/`. The compact installed latest report is
`logs/api_football_archive_closure.json`; the committed measurements preserve
closure-time hashes and evidence independently of that mutable latest report.
No HIST2, modeling, profitability analysis, A5 fairness change or research-cohort
semantic change is part of this closure.

Next operational check: inspect the first complete post-transition unattended
run for zero historical HTTP, unchanged cursor, refreshed zero repair backlog
and protected live quota. Independently review the three post-archive identity
conflicts and stale live statuses as a bounded live-data reconciliation task.
