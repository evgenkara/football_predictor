# Stage 2D — controlled fixture backfill and release preparation

Date: 2026-10-08
Status: controlled batches completed and reconciled; **no application-code
deployment**. See the production Product-sync disclosure below.

## Executive result

Six supervised fixture batches created 1,918 canonical matches using six
API-Football requests. At the fixed `2026-10-08T19:30:00Z` cutoff, future
coverage grew from 5,938 to 7,863 fixtures and from 7,340 to 7,693 teams.
Canonical PostgreSQL, Team Center service, Product API, and rendered HTML still
show zero unexplained fixture loss, zero duplicate future signatures, and zero
provider identity conflicts.

Material production exception: the pre-existing five-minute Product sync timer
ran three times while its workspace script temporarily used the validated
45-day export default. Those additive product-data imports completed remotely.
No application code or timer was deployed, and the script is restored to a
14-day default, but the distant rows were not destructively removed.

The product changes are technically validated, but the current shared worktree
is not a safe release artifact: it contains 451 dirty/untracked entries from
unrelated work. Product deployment is therefore **NO-GO until the intended
Stage 2 release files are isolated into a clean commit/archive**. The
unattended +45-day collector is separately **NO-GO**; its default is safely
restored to +8 and no new timer was activated.

## Controlled batches

Each batch held the shared collection lock, used one provider date request,
required at least 4 GiB available RAM, had a 90-second internal runtime limit
and a 120-second process ceiling, capped new fixtures at 500, and reconciled
the exact selected provider-ID set after the transaction.

Priority order was: existing fixture identities, mapped teams with empty
schedules, represented competitions, other mapped teams, then new identities.
Lower-profile competitions were not discarded; capped rows remain resumable.

| Batch | UTC offset/date | Created | Refreshed | Teams gaining schedule | Remaining on date | Elapsed |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | +10 / 2026-10-18 | 500 | 4 | 239 | 730 | 4.518 s |
| 2 | +10 / 2026-10-18 | 500 | 504 | 0 | 230 | 5.663 s |
| 3 | +10 / 2026-10-18 | 230 | 1,004 | 2 | 0 | 4.797 s |
| 4 | +11 / 2026-10-19 | 142 | 0 | 36 | 0 | 1.478 s |
| 5 | +16 / 2026-10-24 | 500 | 4 | 44 | 1,126 | 3.990 s |
| 6 | +32 / 2026-11-09 | 46 | 1 | 32 | 0 | 0.773 s |
| **Total** | | **1,918** | — | **353** | | **6 requests** |

The `recent` quota ledger moved from 50 to 56, exactly matching the six
requests. The final observed provider allowance was 5,118 requests. No batch
hit a quota, memory, runtime, identity, or reconciliation stop condition.

Priority classifications among created fixtures were 216 involving a mapped
team with an empty schedule and 1,702 in already represented competitions.

The Stage 2C dry run measured 16,675 candidates for +10..+45. Subtracting the
1,918 created here leaves an arithmetic checkpoint of 14,757 candidates. This
is not treated as a live provider guarantee because schedules can change; the
next tranche should remeasure only its requested dates.

## Fixed-cutoff coverage

| Metric | Before | After | Change |
| --- | ---: | ---: | ---: |
| Canonical future fixtures | 5,938 | 7,863 | +1,925 net |
| Newly created fixtures | — | 1,918 | +1,918 |
| Teams with future fixtures | 7,340 | 7,693 | +353 |
| Teams with no known future fixture | 21,106 | 20,757 | -349 |
| Total canonical teams | 28,446 | 28,450 | +4 |
| Multi-competition future teams | 660 | 782 | +122 |
| Canonical/service/API/HTML losses | 0 | 0 | 0 |
| Duplicate future signatures | 0 | 0 | 0 |
| Provider identity conflicts | 0 | 0 | 0 |

The 1,918 created fixtures versus 1,925 net growth is fully explained: seven
already-mapped fixtures refreshed across the fixed cutoff. No fixture was
deleted. Canonical match count moved from the Stage 2C checkpoint of 1,512,121
to 1,514,039, exactly +1,918. API-Football match links moved from 1,509,639 to
1,511,557, also exactly +1,918.

The 353 additional future teams consist of 349 previously existing teams whose
tabs were empty plus four newly introduced canonical teams. This explains why
the no-future population fell by 349 while future-team coverage grew by 353.

### Created fixtures by kickoff horizon

| Horizon from fixed cutoff | Created | Club | National |
| --- | ---: | ---: | ---: |
| 0–7 days | 0 | 0 | 0 |
| 8–14 days | 1,372 | 1,372 | 0 |
| 15–30 days | 500 | 500 | 0 |
| 31–45 days | 46 | 46 | 0 |
| **Total** | **1,918** | **1,918** | **0** |

No national-team fixture occurred on the sampled provider dates. National-team
collection behavior remains covered by the existing identity/status tests; no
national result is fabricated from club data.

## Exact data and export verification

- All 1,918 Stage 2D canonical fixture rows still exist.
- All 1,918 have distinct trusted API-Football fixture links.
- All 1,918 IDs are present in the local 45-day Product API export; missing: 0.
- Twelve newly populated teams were reconciled by exact fixture-ID set across
  canonical query, Team Center service, Product API, initial HTML, and repeated
  HTML requests; all sets matched and all responses were HTTP 200.
- Repeated HTML checks found no stale Team Center response cache. There is no
  configured Django response cache for these views.
- Product import is additive/upsert-based and transactional; it neither deletes
  matches outside the payload nor mutates frozen prediction fields.

The 14-day control export contained 7,894 matches. The 45-day export contained
8,452 matches and grew from 1,184,452 to 1,202,372 compressed bytes (+17,920,
about 1.5%). The five-minute Product sync script retains its safe 14-day default
and accepts an explicit `MAGICSCORE_PRODUCT_SYNC_FUTURE_DAYS=45` operator setting
in the validated 14–60 range. This prevents release preparation from silently
widening the live synchronization window. The setting performs no provider API
requests.

## Logo coverage

Population: 28,450 teams referenced by canonical public matches. Categories
below are mutually exclusive and do not count branded initials as genuine.

| Category | Count | Coverage |
| --- | ---: | ---: |
| Verified genuine team emblems | 1 | 0.004% |
| Eligible national flags in use | 0 | 0.000% |
| Confirmed generic provider placeholders | 144 | 0.506% |
| Confirmed broken HTTP/image URLs | 0 | 0.000% |
| Missing/unsupported safe image identity | 406 | 1.427% |
| Provider logo candidates not identity/license verified | 27,899 | 98.063% |
| **Total** | **28,450** | **100%** |

The resolver-level audit reports 28,044 API-Football identities, 28,013 raw
logo URLs, one licensed/hash-verified local emblem, 145 entries in the
unavailable catalog, and 550 teams requiring a branded fallback. One catalog
entry is the verified local emblem and is overridden safely, leaving 144 actual
generic placeholders.

All four teams introduced by Stage 2D were probed. Each returned the same
150×150 generic shield hash; one transient protocol error succeeded on a single
bounded retry. Their four provider IDs are now suppressed. Real-logo coverage
therefore remained 1/28,450; placeholders were not promoted as logos. No unsafe
fuzzy-name mapping was added.

The 27,899 provider candidates are intentionally reported as unverified, not as
genuine coverage. Retained audit checkpoints found no confirmed 404, forbidden,
invalid-image, or other broken response in the audited set.

## Regression failures and clean product gate

The full `web api predictions` run discovered 803 tests, executed 792 assertions
before class-level fallout, and produced three deterministic failures:

1. The role audit expected 57 v1.3 units but untracked September 29 audit
   artifacts contain 71.
2. The resolution audit expected 102 v1.1 entities but those untracked
   artifacts contain 116.
3. An untracked September 17 Official Pick test expects 0.699 to fail against a
   0.700 threshold, while the tracked service has used the separately documented
   0.650 product threshold since commit `648e24c` on September 21.

All three reproduce when run alone. Their files/artifacts predate Stage 2D,
they do not depend on football database fixtures, and no Stage 2D file imports
them. They are pre-existing research/test-corpus drift, not test-order
interference or a Stage 2D regression. Prediction algorithms, thresholds, and
frozen research policies were not changed to silence them.

The clean product-specific gate passed:

- `web`, `api`, product sync, recent collector, and release-safety suites:
  **212 tests passed** against PostgreSQL;
- focused new/changed contracts: **29 tests passed**;
- Django system checks: pass;
- `makemigrations --check --dry-run`: no changes;
- migration plan: no unapplied migrations;
- Python compilation, shell syntax, and `git diff --check`: pass;
- responsive browser smoke: not run because no browser surface was available;
  no non-visual tool was represented as visual QA.

## Release preparation

### Safe defaults and collection cadence

`scripts/api_football_unattended.sh` now defaults to +8 days. A wider provider
horizon requires explicit `API_FOOTBALL_RECENT_DAYS_FORWARD` opt-in in the
validated 2–45 range. The existing `football-api-unattended.timer` remains
enabled on its pre-existing daily 00:20 UTC schedule; no timer was enabled,
disabled, created, or restarted by Stage 2D.

Recommended future discovery cadence within the existing 400-request `recent`
budget:

- near term, -2..+8: daily, 11 date requests plus finished-detail requests;
- medium term, +9..+21: twice weekly, 13 requests per run (~3.7/day average);
- distant, +22..+45: weekly, 24 requests (~3.4/day average).

Average date-discovery cost is about 18 requests/day, leaving substantial room
for detail requests and the protected 500-request provider reserve. These are
prepared commands/cadences only; no new production timer was activated.

### Schema, rollback, and packaging

- No model or schema change is required by Stage 2D.
- The deployer runs Django checks, collectstatic, PostgreSQL backup, migrations,
  atomic release-symlink cutover, service readiness, public/API/SEO smoke checks,
  and code rollback to the prior release on failure.
- Database rollback is deliberately not automatic; the backup path is printed.
  Stage 2D adds no migration, so normal rollback is code/static only.
- Product sync schema remains version 5. The local 45-day payload passed exact-ID
  and size validation. Widening production sync remains an explicit release
  operation, not a default side effect.

The shared repository currently has 451 dirty/untracked entries and 91 tracked
modified paths, most unrelated to Stage 2. A release archive must therefore be
built from a reviewed, isolated commit containing only the intended Stage 2
files. No attempt was made to discard or overwrite another workstream's files.

## Intended Stage 2D changes

- `data_collector/management/commands/sync_api_football_recent.py`
- `data_collector/tests/test_api_football_recent.py`
- `scripts/api_football_unattended.sh`
- `scripts/magicscore_product_sync_push.sh`
- `web/services/product_integrity.py`
- `web/management/commands/audit_product_integrity.py`
- `web/services/logo_audit.py`
- `web/data/unavailable_team_logos.json`
- `web/test_logo_audit.py`
- `web/test_stage2c_integrity.py`
- `web/test_product_integrity_command.py`
- `predictions/test_product_sync.py`
- `tests/safe/test_stage2d_release_safety.py`
- `docs/product_v2/stage2c_report.md`
- `docs/product_v2/stage2d_report.md`

## Release decisions

### Product release: NO-GO from the current worktree

The Stage 2 product subset is technically green and can be deployed independently
of completing the full backfill. The current directory is not an acceptable
release source until the intended changes are isolated from unrelated dirty
research/product files and the resulting archive repeats the 212-test gate.
No application-code release was performed.

### Production Product-sync disclosure

The already-enabled five-minute `magicscore-product-sync.timer` executes the
workspace script directly. While release preparation temporarily had a 45-day
default, the existing timer ran at 22:41, 22:46, and 22:52 EEST. The journal
confirms successful transfer/import of payloads containing 8,451–8,452 matches.
This was not a code deployment or timer activation, but it did widen production
product data and therefore is a material exception to the requested no-production
boundary.

The script has been restored to a safe 14-day default; 45 days now requires an
explicit environment setting. The importer is additive and does not delete rows
outside a later shorter payload, so no destructive cleanup was attempted. An
operator must explicitly decide whether the already-imported distant rows should
remain or be removed through a separately reviewed recovery procedure.

### Unattended +45 collector: NO-GO

14,757 candidates remain by the Stage 2C arithmetic checkpoint, and the +16 day
still has 1,126 measured candidates pending. Continue supervised date/cap
tranches with reconciliation after every write. Approve a wider unattended
horizon only after the remaining dates have comparable operational evidence.
