# BV-002A2 — live prospective odds reconciliation

## Decision (2026-09-09)

**Continue prospective accumulation; BV-002B remains NO-GO.** Operational retry
scheduling is installed, but successful live retries have not yet been observed.
All 1,948 available snapshots predate the BV-002A1 commit. The aggregate 68.52%
availability rate is not evidence that the corrected collector is reliable.
No value calculations, migrations, historical odds backfill, or snapshot repairs
were performed. No Telegram messages were sent during this task.

Machine-readable measurements, exact bookmaker/bet histograms and all flagged
fixture IDs are in [the evidence file](bv002a2_measurements_20260909.json).

## Baseline and actual deployment

- `main` was clean at `48e74e9`, synchronized with `origin/main` after a successful
  fetch. BV-002A1 is `a485e0e` (2026-09-09 14:36:46 UTC).
- No applicable AGENTS.md exists in this repository or its parent directories.
- Active system unit: `/etc/systemd/system/football-api-unattended.service`,
  user/group `karabass`, working directory `/data/projects/football_predictor`,
  ExecStart `scripts/api_football_unattended.sh`.
- Active timer: `OnCalendar=*-*-* 00:20:00 UTC`, persistent, accuracy one minute.
  It runs recent sync, predictions, injuries, odds, historical backfill,
  normalization, then Telegram reporting. Cron previously contained only comments.
- Last actual run: 2026-09-09 00:20:07–01:26:56 UTC. Its odds stage recorded
  343 candidates, 214 created, 154 available, 60 empty, 5 existing skipped,
  124 coverage skipped, 215 API requests, zero failures, 7,088 remaining.
  This run preceded BV-002A1 and contains no retry counters.
- The same run's historical stage ended with **19 remaining / reserve 50**.
  The subsequent baseline commit `7967ab8` raised the script's historical reserve
  to **900**. That stronger setting has not yet run; it is preserved here.
  Odds in the daily pipeline retain reserve 50, max_requests 1,200 and pacing
  0.25 seconds; injuries and predictions retain all their settings and semantics.

A 24-hour interval spans the entire candidate window. A fixture first processed
at 24 hours has zero further scheduled chances before leaving at 6 hours.

### Installed cadence

The new user crontab entry is:

```cron
40 */2 * * * /data/projects/football_predictor/scripts/api_football_odds_retry.sh
```

This is every two hours at minute 40 in the host timezone, Europe/Kyiv (EEST,
UTC+03 at deployment): 00:40, 02:40, …, 22:40 local. The cron daemon is active,
and the installed crontab was read back and verified. All pre-existing entries
were preserved; installation backup: `/tmp/bv002a2-crontab-before`.
The checked-in entry is `deploy/cron/football-api-odds-retry.cron`.

System-wide timer installation was attempted but `sudo -n` required a password;
no system unit was installed. User systemd has `Linger=no`, so user cron was used
to support unattended operation after logout. There is no second retry timer.

The lightweight helper runs **only odds**, with max_requests **75**, reserve
**100**, and pacing **0.35 seconds**. Both this helper and the daily pipeline lock
`logs/api_football_collection.lock`. The lightweight helper skips a busy lock;
the daily pipeline waits. No expensive historical stage runs more frequently.
Use the helper for manual odds verification too; direct management commands
must not overlap other quota consumers.

A fixture first seen at 24 hours now has roughly nine further scheduled chances
through 6 hours, subject to clock alignment, quota, coverage, host uptime and
lock contention. Twelve runs can consume at most 900 counted requests per day
(including coverage, pages and HTTP retries); reserve 100 still stops collection.
The historical reserve of 900 leaves nominal room for retries, but 75 requests
per run may not serve every fixture on busy days. Earliest kickoff is still
processed first. Actual success and starvation must be measured, not assumed.
Cron has no missed-run catch-up and DST transitions may alter one interval.

## Read-only PostgreSQL reconciliation

The full diagnostic used a PostgreSQL REPEATABLE READ, READ ONLY transaction.
No existing snapshot was updated by the task, including suspicious rows.

At **2026-09-09 14:59:44 UTC**:

| Metric | Count |
| --- | ---: |
| Total snapshots | 2,843 |
| Available | 1,948 |
| Unavailable | 895 |
| Availability | 68.51916989096026% |
| Unavailable, canonical kickoff within inclusive 6–30h | 17 |
| Unavailable, future but outside 6–30h | 33 |
| Unavailable, canonical kickoff already passed | 845 |

At the final **15:04:02 UTC** check, totals were unchanged; time-dependent
unavailable counts were **16 inside**, **30 future outside**, **849 passed**.
The initial separate read-only inspection at 14:54:09 UTC also had 17/33/845.
These partitions use canonical kickoff, as candidate selection does, rather than
potentially stale snapshot kickoff. They are mutually exclusive.

Available captures span **2026-09-02 16:13:42.206511 UTC** through
**2026-09-09 00:23:37.219957 UTC**. Hours to kickoff range from
**6.271427674166667 to 29.460908470833335**.

| Capture date UTC | Available |
| --- | ---: |
| September 2 | 4 |
| September 3 | 93 |
| September 4 | 262 |
| September 5 | 694 |
| September 6 | 500 |
| September 7 | 113 |
| September 8 | 128 |
| September 9 | 154 |

| Stored capture hours | Total | Available | Availability |
| --- | ---: | ---: | ---: |
| [6,12) | 521 | 371 | 71.2092% |
| [12,18) | 1,683 | 1,107 | 65.7754% |
| [18,24) | 538 | 402 | 74.7212% |
| [24,30] | 101 | 68 | 67.3267% |

These are retained-observation buckets: successful capture time for available
rows and first-empty capture time for placeholders. They are **not** a per-attempt
availability curve; promotion changes the retained observation and its bucket.

Bookmaker count distribution among available rows (count: snapshots):
`1:25, 2:76, 3:184, 4:175, 5:191, 6:762, 7:52, 8:43, 9:56, 10:51,
11:66, 12:87, 13:146, 14:34`.

Bet blocks: minimum **1**, median **165**, maximum **609**. Distribution:
**1–49: 86; 50–99: 325; 100–199: 833; 200–399: 569; 400+: 135**.
The evidence JSON retains the complete exact-count histogram. A bet block is
one bookmaker's market block, not a selection or a verified tradable price.

### Invariants and anomalies

- Duplicate `(match, snapshot_label)` groups: **0**.
- Duplicate `(fixture_id, snapshot_label)` groups: **0**.
- Canonical provider identity/mapping conflicts: **0**.
- Capture-at/after-stored-kickoff violations: **0**.
- Stored hours arithmetic, availability/raw-response and bookmaker/bet-count
  mismatches: **0**.
- Incomplete/inconsistent retained pagination: **0** (final full audit).
- Snapshot versus current canonical kickoff mismatches: **53**.
- Raw odds response versus stored kickoff mismatches: **13**.
- Distinct affected rows: **63**, including **33 available** and **30 unavailable**;
  three rows have both kickoff issues.

All flagged IDs and stored/current kickoff timestamps are retained in the
measurement file. Examples: snapshot 2755 / fixture 1558519 has raw kickoff
disagreement; 2626 / 1520863 has canonical kickoff disagreement; 2504 / 1627966
has both. Rescheduling or earlier ingestion inconsistencies are possible causes;
this audit does not establish their cause. Preserve original observations and
exclude unresolved provenance issues from future research selection. Available
rows remain terminal, even if later canonical kickoff changes. An unavailable
row with stale provenance will fail closed if a promotion is attempted.

## Bounded live verification

Credentials and PostgreSQL access were available. Before provider access, the
existing pipeline's quota log was inspected: last same-day observed remaining
was **19**, below the lightweight reserve **100**. No quota refresh request was
made and this is not claimed to be a fresh provider reading.

After deterministic tests passed, the actual collector ran at
**2026-09-09 15:00:25 UTC** via:

```bash
scripts/api_football_odds_retry.sh --max-requests 5 --initial-daily-remaining 19
```

| Metric | Observed |
| --- | ---: |
| Candidates | 189 |
| Retry candidates | 16 |
| Successful existing skipped | 34 |
| New snapshots | 0 |
| Available observations / newly available | 0 / 0 |
| Empty observations | 0 |
| Retry attempted / promoted / still empty | 0 / 0 / 0 |
| API requests | 0 |
| Failures | 0 |
| Known quota ceiling before / after | 19 / 19 |
| Stop reason | daily_reserve |

Coverage was not fetched, so the remaining candidates' provider coverage is
unknown. No provider anomaly was observed because no provider request occurred.
This verifies the live quota stop, **not successful retry behavior**. Provider
availability and promotion measurement remain pending after quota reset.
The initial quota ceiling was written to the operational journal; subsequent
same-day odds runs retain it and do not probe an exhausted allowance.

## Observability and maintenance

`collect_api_football_odds` preserves its human-readable result and emits one
`ODDS_RUN_JSON` record. With `--run-log`, completed results are appended to
`logs/api_football_odds_runs.jsonl`, including timestamps, candidates, created,
available, empty, retry_candidates, retry_attempted, retry_promoted,
retry_still_empty, successful_existing_skipped, failed, coverage_skipped,
api_requests, remaining/reserve, and stop reason. `empty_observations` is
`empty + retry_still_empty`; `available` includes promotions. Newly available
rows are `available - retry_promoted`. Candidate and retry totals across runs
count repeated observations, not distinct fixtures.

Both scheduled paths use the same journal. Known exhausted quota is reused only
for its UTC date; other runs retain existing request/header quota guards.
The journal does not claim an authoritative global quota ledger: another
consumer can spend quota before a fresh client's first response. Direct/manual
consumers must preserve serialization and reserve controls. The client, paging,
pre-kickoff and BV-002A1 persistence logic are unchanged.

The journal is small operational evidence, not an attempt table or an atomic
extension of snapshot persistence. A crash after saving but before journaling
can undercount promotions; failures before a completed result remain in the text
log. Do not infer historical promotions from snapshot rows. Preserve journal
archives when rotating logs, and retain the current UTC day's journal for quota
protection. Malformed JSON fails closed rather than discarding quota history.

The daily Telegram report gains only availability and live pending count lines.
The lightweight schedule sends no Telegram message. Text output goes to
`logs/api_football_odds_retry.log`; daily output stays in the existing log.

Read-only reporting, with optional full raw provenance inspection:

```bash
.venv/bin/python manage.py report_api_football_odds \
  --audit --run-log logs/api_football_odds_runs.jsonl
```

After the next UTC quota reset, the installed cron resumes automatically.
For a deliberately small manual verification using all the normal guards:

```bash
scripts/api_football_odds_retry.sh --max-requests 5
```

First inspect the latest quota observation. If a newer known same-day remaining
value is below reserve, supply it via `--initial-daily-remaining` as above; never
raise a known quota ceiling or lower the reserve to obtain a result.

## Tests and remaining decision gate

Targeted tests: prospective retry semantics plus odds diagnostics/operations.
Broader safe suite: those modules plus global collector, recent sync and Telegram
control. Tests use in-memory SQLite and mocked provider transports. Existing
stale test references were corrected for the already-moved archive progress
helper and report format. Coverage includes same-row promotion, immutable
success, repeat-empty preservation, inclusive window/exclusion, reserve/caps,
paging, provenance diagnostics, journal aggregation/day expiry/corruption,
shared lock contention, bounded helper arguments and compact Telegram output.

For reproduction without touching PostgreSQL, create a temporary settings module:

```bash
cat > /tmp/bv002a2_test_settings.py <<'PY'
from config.settings import *
DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
PY
PYTHONPATH=/tmp:. .venv/bin/python manage.py test \
  data_collector.tests.test_api_football_prospective \
  data_collector.tests.test_odds_diagnostics \
  data_collector.tests.test_api_football_global \
  data_collector.tests.test_api_football_recent \
  tests.safe.test_telegram_control \
  --settings=bv002a2_test_settings --noinput
bash -n scripts/api_football_odds_retry.sh scripts/api_football_unattended.sh
git diff --check
```

Final verification: **40 targeted tests passed; 73 broader safe tests passed**.
Both final runs explicitly patched `requests.sessions.Session.request` to raise
on any unmocked HTTP call. Shell syntax and `git diff --check` passed. No unrestricted
test discovery was used because this repository contains standalone live-provider
scripts. SQLite tests do not prove PostgreSQL concurrent lock scheduling.

No further deployment action is required. Review actual journal runs after reset
and across busy match days: successful same-row promotions, empty retry rates,
coverage/cap starvation, provenance errors, capture hours and competition/market
coverage. The next historical run must demonstrate the configured 900 reserve.
Define research eligibility and sufficiency using these corrected observations
before approving BV-002B. **Current recommendation: NO-GO.**
