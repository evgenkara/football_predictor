# Phase E — Validation, shadow measurements and rollback

Status: complete in the isolated branch; **NO-GO for production cutover** until
provider quotas are reconciled and BSD identities are independently verified.

No real provider request, production write, timer change or deployment was made.

## Acceptance matrix

| Scenario | Evidence | Result |
| --- | --- | --- |
| quota 7500 → 100 | policy update immediately constrains the next atomic reservation | pass |
| quota 100 → 7500 | explicit configuration update raises the budget; it is never inferred | pass |
| unlimited daily plan | daily ceiling may be unlimited while minute/hour/rolling limits remain enforced | pass |
| exhausted budget | reservation is denied before transport | pass |
| HTTP 429 / Retry-After | cooldown is stored and subsequent reservations are denied until expiry | pass |
| API error | append-only receipt/metric are retained and the task is retried up to its configured bound | pass |
| concurrent workers | 24 attempts through 12 threads with a limit of 7 produced exactly 7 reservations | pass |
| idempotency / duplicate prevention | idempotency keys plus database constraints prevent duplicate debits, tasks and normalized versions | pass |
| RAW preservation / replay | executor stores immutable receipts; replay creates a new normalization version without transport | pass |
| new provider | a fake adapter was registered and executed without scheduler changes | pass |

Trusted quota headers can only lower currently available capacity. They cannot
raise a configured ceiling. Unknown quota is fail-closed. Response headers are
allow-listed before storage so authorization/cookie values are not persisted.

## Quantitative coverage audit

The measurement was performed read-only against the existing local PostgreSQL
data, with bounded iterators. Values are distinct canonical matches.

| Capability/source | API-Football baseline | Existing normalized increment | RAW replay potential beyond API-Football |
| --- | ---: | ---: | ---: |
| statistics | 913,327 | +2,438 (Goal +76, JLeague +2,362) | BSD +703 |
| lineups | 1,503,366 | +72 (Goal) | BSD +42 |
| events | 1,503,366 | not previously materialized as a unified increment | BSD +48 |

BSD replay details: statistics 7,572 receipts / 7,485 parsed / 87 rejected /
7,193 canonical matches; lineups 4,193 parsed matches; events 5,065 parsed
matches. All counted BSD receipts passed the current safe match-identity gate,
but zero BSD links are marked manually verified. Consequently these figures are
shadow potential, not production-admitted coverage and must not be added blindly
to the existing increment because cross-provider overlap is possible.

Goal replay independently reproduced +76 statistics and +72 lineup matches
beyond API-Football. Highlightly currently has no stored receipts, so measured
increment is zero rather than an estimate.

Machine-readable measurements are in
`phase_e_coverage_measurements.json`.

## Verification

- Django system check and migration drift check pass.
- Pipeline and Product Sync regression tests pass: 27/27 on the isolated test
  DB, including the concurrent reservation test.
- Python compilation and `git diff --check` pass.
- Candidate tracked files were scanned for common credential patterns; RAW and
  environment files are excluded from Git.

## Residual risks and required operator actions

1. Sample and approve BSD identity links, especially the 703/42/48 incremental
   candidates, before materialization or product delivery.
2. Configure actual provider endpoint costs, reset timezones and all minute,
   hour and rolling limits from signed contracts/provider dashboards. An
   unlimited daily allowance must not erase shorter limits.
3. Reconcile legacy collector consumption into the opening quota windows.
4. Run staging shadow mode for at least one complete reset cycle and compare
   reservations with trusted provider headers/dashboard totals.
5. During cutover, disable exactly one legacy collector before enabling the
   corresponding v2 executor. Keep API-Football Odds M20 on its current path
   until separately approved.
6. Apply migrations and Product Sync schema v6 only after both source and VPS
   importers are compatible. Dry-run every bounded history export first.

The pinned release also has a pre-existing cross-branch test-discovery problem:
two optional `tests/safe` Telegram modules import report builders absent from
`1d25238...`. Those modules cannot be used as a release-wide gate without first
reconciling the divergent branches; no unrelated Telegram implementation was
copied into this branch.

## Rollback

Stop the opt-in v2 executor and re-enable the single legacy schedule that was
disabled for that provider. Existing collectors are unchanged, RAW is
append-only, migrations are additive/non-destructive, and historical product
exports are separate. Do not delete quota debits, receipts or normalization
attempts during rollback; retain them for reconciliation.
