# BV-002A3 — production odds retry deployment package

## CURRENT MODE

Read-only unit inspection on 2026-09-09 confirmed production user/group
`karabass`, project `/data/projects/football_predictor`, network-online and
PostgreSQL ordering, mount dependency, unbuffered output, 10h start timeout,
nice/IO priorities, and no restart policy. The existing service has no flock.
The repository template preserves those settings and adds only shared locking
and its successful collision exit code.

The actual full timer is `OnCalendar=*-*-* 00:20:00 UTC`, `Persistent=true`,
`AccuracySec=1min`. That is currently 03:20 Kyiv time, but becomes 02:20 in
winter. This differs from a year-round 03:20 local specification. **Do not
change this timer in BV-002A3.** No full-timer template is installed here.

API plan: 7500 requests/day. BV-002A2 observed prospective odds usage of
127–1117/day, historical backfill 5256–7000/day, and only 19–358 remaining
on observed high-load days. These observations are historical, not guarantees.

## TEMPORARY MODE

**Temporary mode exists only while historical archive backfill is consuming
most API quota.**

- Existing full pipeline: currently 03:20 local (actual UTC definition above).
- Added odds-only run: 15:20 local system time, once daily, window 6–30h.
- Historical backfill: max 7000, temporary daily reserve **900**, previously 100.
- Odds-only: max **450**, interval **0.25s**, daily reserve **400**.
- Recent sync, predictions, injuries and initial T24 odds budgets are unchanged.

`Persistent=false` deliberately discards missed retry timer events. A boot-time
catch-up could spend quota near the full pipeline or add a catch-up plus the
scheduled run on the same day. `AccuracySec=1min` permits normal scheduling
coalescing; 15:20 is not a hard real-time execution guarantee. No random delay.
Local timezone/DST governs the new timer; confirm the host timezone before enabling.
Do not manually start odds-only as part of deployment.

## WHY 12H RETRY

The extra run is approximately 12h after the current full timer and samples
later provider availability within the existing 6–30h candidate window. Successful
snapshots remain terminal; unavailable snapshots can be retried only while
eligible. Odds-only also captures new candidates that entered since morning;
it is not restricted to previously empty rows. There is no new snapshot horizon.
Not every empty fixture will remain eligible at the next invocation.

## QUOTA BUDGET

A backfill stop near 900 remaining leaves room for up to 450 odds requests and
about 450 remaining, above the retry guard of 400. This is a planned buffer, not
a reservation: other consumers, first-pass spending, provider quota reset timing,
coverage requests, pagination and failed HTTP attempts affect actual headroom.
The existing collector quota guards are authoritative. A 450-request cap is not
450 fixtures. Morning stages may already consume enough to reduce retry capacity.
The shared lock prevents overlap of these services; it does not reserve quota
against unrelated consumers. No safety guard elsewhere is reduced.

## SHARED LOCK

Both ExecStart commands use:

```text
/usr/bin/flock -n -E 75 /tmp/football_api_football.lock <script>
```

The exclusive lock spans the child script and its foreground descendants.
Collision returns immediately with 75 without starting the script; systemd's
`SuccessExitStatus=75` treats that as an expected successful skip. Other child
exit codes propagate and fail the unit (75 is reserved for collision; an actual
child exit 75 would also be considered success). Neither service restarts or
queues a replacement run. Full/odds collisions work symmetrically. A skipped
run has no script start/finish log because the script never ran; inspect the
unit journal and `ExecMainStatus=75` to distinguish it from executed success.

The path matches the historical cron convention. All manual/cron entry points
must cooperate with this same lock; do not run scripts directly. Confirm any
legacy cron is disabled or uses this lock before activation. Existing active
processes from the old unlocked service do not acquire a lock retroactively.
Wait for them to finish before integration. Never unlink/rotate the lock while
held: that can create a second inode and permit overlap. Verify an existing lock
is a regular file writable by karabass. There is no Django-level long-lived lock.

## DEPLOYMENT PLAN

This document contains operator commands for later execution. None were activated
by this preparation task. Do not merge the full codex-development branch.

### Minimal code transfer

Audited origin/main: `c931ef1` (Fix recent API-Football quota guard).
`0c64e2f` changes three existing Python files and adds one semantics document.
All three existing files on origin/main are byte-identical to its parent
`687a684`. The unattended script also matches origin/main before BV-002A3.
Thus reconciliation commit `687a684` is not an additional production dependency.

```bash
git merge-tree --write-tree --merge-base=0c64e2f^ origin/main 0c64e2f
```

The clean result tree is `a830ef92125106b33cf16b245a830085b76f1d12`.
No production checkout or branch was modified by this audit.
Required transfer is **0c64e2f plus the commit titled
`BV-002A3 prepare odds retry production deployment`**, in that order. BV-002A2
is analysis only and need not be transferred. Record the actual A3 commit SHA
from the completion report. Transfer these objects via an operator-approved
fetch or offline Git bundle; this task does not push.

1. Review both patches and repeat the integration audit if production HEAD changed.
   Record production HEAD, unit files, timer enabled states and any drop-ins.
   Verify production path, main branch, clean tracked/untracked status and source
   objects. Stop on local changes or conflicts; do not reset or stash automatically.
2. Establish an operator maintenance window: stop timer firing and legacy cron
   scheduling; let any active collectors finish. Stopping a timer does not stop
   its active service. Do not interrupt historical collection to deploy.
3. In an isolated staging checkout based on production main, cherry-pick only
   the two reviewed commits and run the isolated checks below. Resolve no conflicts
   without review. Then the operator may repeat those exact cherry-picks on clean
   production main while collectors are idle. No automatic Git integration is
   included in the helper.
4. From integrated production main, run as karabass:

   ```bash
   /data/projects/football_predictor/scripts/deploy_bv002a3_odds_retry.sh
   ```

   This defaults to dry run. It checks the exact repository/helper location,
   main branch, clean worktree, required A1 source object and runtime-file parity,
   executable scripts, shell syntax, units, status and installation diffs.
   Review drop-ins with `systemctl cat` too: an override could replace ExecStart.
   The helper fails closed on runtime divergence, even if intentional.
5. Only after explicit operator review, run the same helper with `--apply`.
   It requires all four units inactive/failed, obtains the shared lock, backs up
   existing units under the printed `/var/tmp/bv002a3-units.*` directory and
   installs the three templates using sudo. It does not edit code, fetch, invoke
   Django, reload the manager, start services or enable timers. If an installation
   fails partway, keep timers stopped and restore from the printed backup.
6. Separately, the operator reviews effective units/drop-ins, then activates:

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now football-api-odds-retry.timer
   sudo systemctl start football-api-unattended.timer
   systemctl cat football-api-unattended.service football-api-odds-retry.service
   systemctl list-timers football-api-unattended.timer football-api-odds-retry.timer
   ```

   Preserve the previous full timer enablement. Its Persistent=true may catch up
   a missed full run when restarted: choose the maintenance window accordingly
   and inspect its next elapse before leaving it enabled. Confirm both effective
   ExecStart values retain the shared lock and the full timer schedule is unchanged.

Logs: existing `logs/api_football_unattended.log` and dedicated
`logs/api_football_odds_retry.log`. The retry script appends stdout/stderr without
filtering and records ISO start/finish timestamps and the original exit status.
Log-directory/open failures occur before redirection and appear in the journal.

Validation commands (isolated checkout, never production settings):
`origin/main` does not contain `config/settings_test.py`. In a disposable staging
checkout only, copy that test-only file from codex-development as an untracked
test fixture before these Django checks. It overrides credentials and uses
in-memory SQLite while importing that checkout's own installed-app configuration.
Do not transfer unrelated test-settings commits or copy any `.env`. The preparation
audit also ran this minimal origin/main+A1+assets combination under `/tmp`.

```bash
bash -n scripts/api_football_unattended.sh
bash -n scripts/api_football_odds_retry.sh
bash -n scripts/deploy_bv002a3_odds_retry.sh
systemd-analyze verify deploy/systemd/football-api-unattended.service deploy/systemd/football-api-odds-retry.service deploy/systemd/football-api-odds-retry.timer
.venv/bin/python tests/safe/test_bv002a3_deployment.py
DJANGO_SETTINGS_MODULE=config.settings_test .venv/bin/python manage.py test data_collector.tests.test_api_football_prospective --verbosity=1
DJANGO_SETTINGS_MODULE=config.settings_test .venv/bin/python manage.py makemigrations --check --dry-run
git diff --check
```

The original full unit's RuntimeMaxSec=10h is preserved, but systemd warns it has
no effect for Type=oneshot; TimeoutStartSec=10h remains effective. No restart loop.
BV-002A1 and BV-002A3 introduce no model changes and require no migrations.

## ROLLBACK PLAN

Operator-only commands:

```bash
sudo systemctl disable --now football-api-odds-retry.timer
sudo systemctl stop football-api-unattended.timer
```

Wait for any running full/odds service to finish. In production main, change only
`collect_api_football_global`'s `--daily-reserve 900` back to `--daily-reserve 100`
in `scripts/api_football_unattended.sh`; preserve max 7000 and all other options.
Review and record that targeted rollback in Git. Check `bash -n` and the diff.
Keep shared service locking and BV-002A1 semantics; they need no rollback to
remove the temporary cadence. Restart the existing full timer after checking its
Persistent catch-up behavior. Leave the odds timer disabled. No manager reload
is needed when only disabling a timer and changing the script.

For a failed unit installation before activation, restore each existing unit from
its named backup using `sudo install -o root -g root -m 0644 BACKUP/UNIT
/etc/systemd/system/UNIT`. For `.absent` markers, newly installed units may remain
on disk disabled; no removal is necessary. Operator reloads only after reviewing
the restored configuration. Never start either collector as a rollback test.

**Leave already captured successful odds snapshots untouched.** Do not delete
snapshot rows, rewrite raw responses, revert captured data, or restore the DB.

## POST-DEPLOYMENT METRICS

Record deployment timestamp D in UTC and host timezone. Cohort identity is
`(match_id, snapshot_label)`, assigned to the UTC day it first enters the 6–30h
window after D (normally kickoff minus 30h). Exclude fixtures already in the
window at D and all old empties merely present in storage, including the historical
895 empties. Record rescheduled/late-discovered fixtures separately; avoid
silently changing denominator membership. Close a cohort only after all its
fixtures have kicked off, retaining actual capture-before-kickoff checks.

By cohort entry day retain raw counts for:

- New candidates N (unique eligible fixtures, including never attempted).
- First-attempt available A and first-attempt empty E; separately failed,
  quota-limited and never attempted fixtures.
- Retry attempted R, retry still empty S, retry promoted P.
- Final available before kickoff F; missing final snapshots remain in N.

Report `retry promotion rate = P / R` and
`final prospective availability rate = F / N`, with numerators/denominators next
to percentages. Zero denominators are N/A. R counts fixture-attempts per invocation,
not pages; a fixture retried twice contributes twice. P counts promotions. S + P
need not equal R because attempts can fail or be interrupted. Also retain
first-attempt availability A/(A+E), with failures reported separately.

Actual implemented run counters are `retry_candidates`, `retry_attempted`,
`retry_promoted`, `retry_still_empty`, `successful_existing_skipped`.
CLI labels are respectively `Retry candidates`, `Retry attempted`,
`Retry promoted`, `Retry still empty`, `Successful existing skipped`.
Existing `created`, `available`, `empty`, request totals and quota stop reasons
are retained in both logs. No counter names are changed.

**Measurement limitation:** these are run aggregates, not cohort/fixture event
logs. Repeated empties do not change a row; promotion replaces the original
empty capture. A later DB query cannot reconstruct first-attempt status or
per-fixture retry attempts. Do not claim exact cohort R/P from aggregate logs
mixing legacy and new candidates. Before activation, arrange read-only exports
of cohort membership and snapshot states around each run and retain logs outside
mutable snapshots. Those exports support N/A/E/F and state transitions, but
partial attempts and mixed cohorts still need a separately reviewed fixture-level
observation mechanism for exact cohort R/S/P. Until that exists, mark those cohort
cells unavailable and show run-level ratios separately, explicitly labelled.
No new event schema, instrumentation, DB query or production export is executed
by BV-002A3. This measurement limitation is not evidence of retry success/failure.

Observe at least **3 complete daily cycles**, preferably **5–7** before major
conclusions. Account for cohort maturity, lock skips, quota exhaustion and provider
coverage. Emergency correctness/quota fixes do not wait for a week of observation.

## POST-BACKFILL PLAN

After historical archive backfill finishes, reassess quota and measured availability,
then separately approve a reserve/cadence change. More frequent retries remain
future documentation only: this package adds no 8h cadence, 11:20/19:20 runs,
T6 or T1 horizons. Do not leave the 900 backfill reserve unexplained as a permanent
policy; review removal together with the temporary retry mode.
