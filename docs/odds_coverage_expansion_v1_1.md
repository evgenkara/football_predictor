# Magicscore Odds Coverage Expansion v1.1

This tranche turns the provider-independent Foundation v1 contract into an
offline-auditable capture queue. It does not change cutoff tolerances, router
thresholds, model features, or scientific comparison semantics.

## Capture policy

Targets are `T24`, `T12`, `T6`, `T3`, `T1`, and `CLOSE`. A normal target opens
one Foundation tolerance before its target time and closes at the target time.
This preserves strictly-as-of resolution. `CLOSE` opens one hour before kickoff
and closes five minutes before kickoff, leaving a transport/transaction safety
margin and prohibiting post-kickoff persistence.

The queue is deterministically reconstructed from fixtures, immutable receipts,
canonical quotes, provider mappings, target windows, and quota state. No new
mutable scheduler table is required. A fixture/cutoff is omitted when CORE_3 is
already satisfied. Due work is ranked by high-value fixture membership, expected
CORE_3 gain, cheap one-market completion, deadline proximity, and safe provider
identity. Identity thresholds remain unchanged.

Request cost is estimated from known pagination for the fixture (one page when
unknown). The executor checks the actual HTTP-attempt count before every page.
If quota stops pagination, no snapshot is persisted and the next run restarts
from page one. Complete receipts are written transactionally and an already
satisfied target is rechecked immediately before HTTP.

## Safe commands

```bash
python manage.py audit_magicscore_odds_gaps --date 2026-09-29
python manage.py plan_magicscore_odds_capture --date 2026-09-29 --max-requests 50
python manage.py capture_magicscore_odds_targets --dry-run --date 2026-09-29 --max-requests 20 --provider api_football
```

The capture command performs no network I/O unless `--execute` is explicit.
OddsPapi remains shadow-only and BETON remains under its independent conservative
capture command. Execution rejects those providers rather than silently enabling
polling.

## Reports

The gap artifact records nearest snapshots before and after every target,
distance, providers, per-market resolver states and blockers. Reports separate
achieved coverage from conditional capture opportunities, show all source-set
combinations, provider marginal value, T24 market blockers, and model readiness
at every fixed cutoff. `ANY_USABLE_CUTOFF` and `BEST_PREMATCH_CUTOFF_AVAILABLE`
are operational telemetry only and must not mix cutoffs in scientific comparisons.
