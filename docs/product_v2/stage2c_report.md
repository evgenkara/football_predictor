# Stage 2C finalization — fixture integrity and logo coverage

Date: 2026-10-08
Status: validated in the workspace; **not deployed**; no timer was added or enabled.

## Stage 2D follow-up

Stage 2D continued from this checkpoint using six supervised, one-request
batches. It created 1,918 additional canonical fixtures and raised fixed-cutoff
future coverage from 5,938 to 7,863 fixtures, with zero canonical-to-public
loss. The seven-fixture difference between created rows and net growth came
from existing mapped fixtures refreshed across the fixed cutoff; no deletion
occurred. Full measurements, release gates, and the remaining collector backlog
are recorded in `docs/product_v2/stage2d_report.md`.

## Executive result

PostgreSQL is healthy and accepting connections. The retained evidence shows an unclean host interruption followed by successful automatic WAL recovery, not a PostgreSQL out-of-memory, full-disk, or corruption failure.

A controlled API-Football import for UTC day +9 created 1,642 canonical fixtures. It gave 435 previously empty teams an upcoming schedule. At the fixed measurement cutoff, future coverage increased from 4,292 to 5,940 fixtures and from 6,903 to 7,340 teams. Every eligible future canonical fixture remained available through Team Center, Product API, and rendered HTML: confirmed loss was zero at every layer.

The remainder of the +45-day horizon was then measured without writes. Days +10 through +45 contain 16,772 provider rows, including 16,675 potential new fixtures across 543 competitions. This is a material import, so it was not converted into a full write during the bounded validation run.

Deployment recommendation: **NO-GO for an unattended +45-day rollout today.** The code and controlled import path are working, but the measured 16,675-row remainder should be imported in supervised batches with reconciliation after each tranche. The existing Team Center/API fix itself has no known canonical-to-public loss.

## 1. PostgreSQL failure and recovery

### Confirmed cause

The PostgreSQL log records that the database system was interrupted while running, then removed a stale PID and completed automatic crash/WAL recovery on the next host boot:

- last known running time: 2026-10-07 17:29:44;
- recovery completed and an end-of-recovery checkpoint was written;
- ready for connections: 2026-10-07 21:28:44;
- no `PANIC`, corruption, checksum failure, or unrecoverable WAL error was found.

The retained journal cannot distinguish power loss from a forced reboot or another abrupt host shutdown. It does establish that PostgreSQL itself did not stop because of disk exhaustion or an OOM kill. The connection failure seen from a restricted process namespace was not a continuing host outage.

### Current health

| Check | Result |
| --- | --- |
| `postgresql@16-main` | active |
| `pg_isready` | accepting connections on `/var/run/postgresql:5432` |
| Available RAM | 22 GiB of 27 GiB |
| Swap | 587 MiB used of 2 GiB |
| `/data` | 799 GiB free, 5% used |
| Root filesystem | 25 GiB free |
| OOM/kernel I/O evidence | none found |

No database files were deleted or reset, and no destructive recovery was attempted.

If the condition repeats, the safe operator sequence is:

```bash
sudo pg_ctlcluster 16 main status
sudo journalctl -u postgresql@16-main -n 300 --no-pager
sudo tail -300 /var/log/postgresql/postgresql-16-main.log
sudo pg_ctlcluster 16 main start
pg_isready
```

Stop and escalate instead of running `initdb`, deleting a PID/data directory, resetting the cluster, or using recovery settings that can discard WAL.

## 2. Read-only baseline

The full baseline command was:

```bash
.venv/bin/python manage.py audit_product_integrity \
  --future-days 60 --full --output /tmp/stage2c_baseline.json
```

It used database aggregation and streaming logo iteration; it did not load the Match table into Python memory.

### Population and data-flow baseline

| Measure | Baseline |
| --- | ---: |
| Canonical teams | 28,441 |
| Teams with future canonical fixtures | 6,903 (24.27%) |
| Teams with no known future fixture | 21,538 (75.73%) |
| Future canonical fixtures | 4,292 |
| Fixtures linked to API-Football identity | 4,292 (100%) |
| Empty Team Center schedules despite canonical fixtures | 0 |
| Partially missing Team Center schedules | 0 |
| Service losses | 0 |
| Product API losses | 0 |
| Rendered HTML losses | 0 |
| Duplicate future signatures / self-fixtures | 0 / 0 |

Baseline status distribution was 4,269 scheduled, 20 postponed, 2 cancelled, and 1 awarded. Statuses were not rewritten to make a fixture appear confirmed.

### Baseline kickoff horizons

The following fixed cutoff (`2026-10-08T19:06:38.987034Z`) avoids moving-now artifacts. National classification was based on explicit competition identity, not team-name inference.

| Horizon | All fixtures | Club | National | Distinct teams |
| --- | ---: | ---: | ---: | ---: |
| 1 day | 455 | 432 | 23 | 909 |
| 7 days | 3,886 | 3,814 | 72 | 6,790 |
| 14 days | 4,285 | 4,211 | 74 | 6,901 |
| 30 days | 4,292 | 4,218 | 74 | 6,903 |
| 45 days | 4,292 | 4,218 | 74 | 6,903 |

The identical 30/45-day totals confirmed the old collection-horizon cliff.

### Wider public-data baseline

- Completed canonical results: 1,444,830; public-query losses: 0.
- Stored standings snapshots: 557.
- Canonical completed tournament/seasons: 8,768.
- Knockout tournament/seasons detectable from provider rounds: 4,042.
- Raw lineups stored/nonempty: 1,503,283 / 776,681.
- Raw player payloads stored/nonempty: 1,503,283 / 159,901.
- Relevant competitions: 1,282; provider-logo identities: 1,246; missing identities: 36.

## 3. Controlled future-fixture discovery

The collector now supports `--start-offset`, `--dry-run`, and `--summary-only`. Dry runs execute the real date-index requests and identity lookup while making zero database writes.

### Quota and request cost

| Operation | Date range | Requests | Writes |
| --- | --- | ---: | ---: |
| First bounded dry probes | +9 | 2 | 0 |
| Controlled import | +9 | 1 | yes |
| Remaining-horizon dry run | +10 through +45 | 36 | 0 |
| **Directly attributable total** | | **39** | |

The `recent` quota consumer moved from 11 to 50 requests, exactly matching those 39 calls. The provider reported 5,138 daily requests remaining after the run. Other already-running quota consumers also made requests during the measurement; those are not attributed to Stage 2C. The shared lock, daily reserve, per-consumer budget, request interval, and provider remaining-header checks stayed active.

### +9 dry run and controlled import

The write-free probe returned 1,658 provider rows: 1,642 new candidates and 16 existing provider fixture IDs. Statuses were 1,655 `NS`, 2 `TBD`, and 1 `CANC`.

The matching one-day import then:

- created 1,642 canonical fixtures and API-Football fixture identities;
- refreshed 16 existing mapped fixtures rather than duplicating them;
- preserved 1,639 scheduled, 2 TBD, and 1 cancelled states;
- preserved provider provenance in raw data;
- created only 5 genuinely new canonical team identities;
- changed no historical home/away relationships;
- produced zero duplicate future signatures.

All 1,642 new canonical rows have an API-Football external fixture ID. Total canonical matches and API-Football links each increased by exactly 1,642, proving that the identity upsert did not create orphaned matches.

### +10 through +45 no-write measurement

The 36-date dry run reported:

- provider rows: 16,772;
- already mapped fixture IDs: 97;
- potential new fixture candidates: 16,675;
- competitions: 543;
- statuses: 16,764 `NS`, 6 `CANC`, 1 `PST`, 1 `TBD`;
- database writes: 0.

This validates that the collector really requests beyond the previous +8-day horizon. It also quantifies why a full write was intentionally deferred: 16,675 candidates require staged reconciliation rather than treating a successful HTTP loop as deployment proof. No historical reimport, fixture details sweep, or new production timer was started.

## 4. Reconciliation after controlled import

### Coverage change

| Measure | Before | After | Change |
| --- | ---: | ---: | ---: |
| Total canonical teams | 28,441 | 28,446 | +5 |
| Teams with future fixtures | 6,903 | 7,340 | +437 net |
| Teams gaining a schedule directly from new +9 rows | 0 | 435 | +435 |
| Teams with no known future fixture | 21,538 | 21,106 | -432 net |
| Future canonical fixtures at fixed cutoff | 4,292 | 5,940 | +1,648 net |
| Newly created canonical fixtures | 0 | 1,642 | +1,642 |
| Canonical-to-service/API/HTML losses | 0 | 0 | 0 |

The +1,648 fixed-cutoff change consists of 1,642 newly created rows plus a net 6 existing fixtures moved across the cutoff by normal concurrent refresh activity. Likewise, +437 net future teams differs from the 435 directly attributable newly populated teams because near-now fixtures were being refreshed concurrently.

### Post-import fixed horizons

| Horizon | All fixtures | Club | National | Distinct teams | Change in all |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 day | 455 | 432 | 23 | 909 | 0 |
| 7 days | 3,884 | 3,812 | 72 | 6,788 | -2 |
| 14 days | 5,933 | 5,855 | 78 | 7,338 | +1,648 |
| 30 days | 5,940 | 5,862 | 78 | 7,340 | +1,648 |
| 45 days | 5,940 | 5,862 | 78 | 7,340 | +1,648 |

The two-fixture seven-day movement is an existing-provider refresh at a time boundary, not deletion by the +9 import. Of the new rows, 1,638 were club competition fixtures and 4 were explicitly identified national competition fixtures.

### Website/API proof and cache check

Ten teams that had no baseline future schedule were sampled after import. For each team, the exact canonical fixture-ID set equalled:

1. `team_future_matches()`;
2. Product API response fixture IDs;
3. rendered Team Center `data-match-id` values.

The same ID equality held on immediate repeated requests. No Team Center response cache was found, and repeated rendering showed that a stale cached response did not conceal the newly imported fixtures. Home/away ownership and `(start_timestamp, id)` ordering remained canonical and deterministic. Existing URLs and SEO routes were unchanged.

### Remaining missing-schedule classification

| Class | Count | Interpretation |
| --- | ---: | --- |
| A — canonical fixture missing from website | 0 | No unexplained public-flow loss. |
| B — measured provider candidate not yet imported | 16,675 | Explicitly measured for +10..+45; deferred for supervised batched import. |
| C — no known canonical future fixture | 21,106 teams | “Unknown locally,” not proof the provider has no fixture; this count will change when B is imported. |
| D — unsafe name-only identity candidate | 846 teams in 392 collision groups | Deliberately not fuzzy-merged. Provider identity conflicts affecting future canonical rows: 0. |

## 5. Real team-logo coverage

Fallback placeholders are not counted as real logos.

| Measure | Before import | After verification |
| --- | ---: | ---: |
| Publicly referenced teams | 28,441 | 28,446 |
| API-Football team identities | 28,035 | 28,040 |
| Raw provider logo URLs | 28,004 | 28,009 |
| Locally licensed/hash-verified real logos | 1 | 1 |
| Provider URLs still unverified | 27,899 | 27,899 |
| Known broken/generic-placeholder provider media | 136 | 141 |
| Missing safe provider identity | 406 | 406 |
| Branded fallback required | 541 | 546 |
| Unsafe mapping mismatches | 0 | 0 |

The five newly created teams each returned HTTP 200 PNG media, but all five files had the same generic shield hash. Visual inspection and hash comparison confirmed that these were placeholders, not team crests. Their provider IDs and shared hash are now suppressed by the unified resolver, so the site displays the branded fallback and does not report fake coverage. The five bounded media checks were not API-Football fixture-quota calls.

No audited team had both trusted national-team metadata and a safe country code requiring a new flag fallback. Logo identity continues to use canonical metadata and validated provider IDs only; no fuzzy-name logo assignment was introduced. The same resolver remains available to homepage fixtures, match details, Team Center, standings, brackets, and Product API.

## 6. Code changes in this finalization pass

- `data_collector/management/commands/sync_api_football_recent.py`
  - added bounded offset, zero-write dry run, compact summaries, validation, and candidate/status accounting;
- `data_collector/tests/test_api_football_recent.py`
  - proves a bounded dry run performs requests but creates no match, raw, or external-ID rows;
- `web/services/logo_audit.py`
  - recognizes the newly confirmed generic shield hash;
- `web/data/unavailable_team_logos.json`
  - suppresses the five verified generic-placeholder provider IDs;
- `web/test_logo_audit.py` and `web/test_stage2c_integrity.py`
  - protect hash classification and resolver fallback behavior;
- `docs/product_v2/stage2c_report.md`
  - records the actual recovery, collection, reconciliation, and logo measurements.

The earlier Stage 2C service, API, monitoring, status, and +45 collector configuration changes remain as documented in the repository worktree. Prediction models, frozen evaluations, and odds pipelines were not modified by this task.

## 7. Tests and validation

- `python -m compileall` for touched Python modules: pass.
- `bash -n scripts/api_football_unattended.sh`: pass.
- `git diff --check`: pass.
- PostgreSQL-backed `web`, `api`, recent-collector, and prediction product-contract suite: **206 tests passed**.
- Final isolated recent-collector suite after compact-summary support: **6 tests passed**.
- Django system checks: pass.
- Full integrity checker before and after import: pass, with zero canonical/service/API/HTML fixture losses.
- Exact fixture-ID reconciliation for ten previously empty team pages: pass on initial and repeated requests.
- Desktop/mobile UI was not redesigned in this finalization pass; existing Stage 2B rendering regressions remained in the passing web suite.

## 8. Monitoring and deployment gate

The read-only checker remains available as:

```bash
.venv/bin/python manage.py audit_product_integrity \
  --future-days 60 --output /path/to/metrics.json
```

Use `--full` for lower-frequency completed-results, standings, knockout, lineup/player, and competition-logo measurements. The checker reports structured canonical/service/API/HTML loss metrics and streams logo classification in batches. No new production timer was enabled.

### Recommendation

**NO-GO for enabling the unattended +45-day collector in production now.** Before that approval:

1. import +10..+45 in supervised, quota-capped tranches rather than one 16,675-candidate write;
2. rerun the exact-ID integrity checker after every tranche;
3. require zero duplicate signatures, zero canonical-to-public loss, and stable historical relationships;
4. monitor database write/lock duration and provider quota headers;
5. retain cancelled, postponed, and TBD semantics exactly as supplied.

The controlled +9 result is suitable evidence that the code path works. It is not sufficient evidence to activate the larger unattended production workload. No deployment was performed.
