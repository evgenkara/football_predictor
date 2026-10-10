# GOAL API quota coordination

Status: implemented and tested in an isolated worktree/database. **Not production-ready until independent acceptance.** The production timer remains operator-disabled.

## Audit findings

- Base/worktree commit was `6b6efcf` on the separate `provider-pipeline-v2` worktree.
- `magicscore-goal.service` ran `/usr/bin/flock ... scripts/goal_cycle.sh`; its timer was configured for 06:15, 12:15, 18:15 and 23:15 Europe/Kyiv with `Persistent=false`.
- Journal evidence for 2026-10-09 23:15 shows the service stopped before HTTP: `collect_goal_api` rejected `--limit 1500` because the command accepts only `1..100`.
- The failed script was an untracked production file. The current production copy was created at 2026-10-10 00:05 with `--limit 100`, after the failure. No repository commit records that hotfix.
- `--limit` is GOAL's page size, whose command guard is 100. It is not a daily quota. The earlier value 1500 conflated page size with a collection/request budget; 100 is the valid page-size correction.
- The old shell wrapper summed `ProviderFetchRun.request_count` over a rolling 24 hours. This was neither the provider's 00:00 UTC calendar day nor atomic, omitted the standalone research collector, and counted network-uncertain attempts inconsistently.
- Legacy commands called `GoalApiClient` directly. The research campaign used an unrelated file checkpoint/ledger. Concurrent processes could therefore exceed the account limit.
- The 2026-10-09 research ledger records 1,000 GOAL attempts (999 HTTP successes and one 429). Import is now available through an idempotent command; request fingerprints prevent double debit.
- Production `.env` was never shell-sourced or printed during this work. Tests used a dotenv parser and an isolated database. No real provider HTTP request was made.

## Implemented contract

- One provider-wide `ProviderQuotaPolicy`: 1,000 requests per UTC calendar day, reset at 00:00 UTC.
- One unit is atomically reserved in PostgreSQL before every legacy or research HTTP attempt. Success, HTTP error, 429 and network-uncertain attempts remain charged.
- A one-request noncritical safety reserve means a new batch is rejected at 999/1000.
- The first partial UTC day after bootstrap is fail-closed. `ledger_complete_from_utc` is set once to the following 00:00 UTC and is not moved by later bootstrap runs.
- Trusted response headers can only lower the active remaining amount; they cannot increase the configured budget.
- 429 starts a `Retry-After` cooldown (60 seconds if absent). An active cooldown survives UTC midnight and blocks all applicable processes.
- Request idempotency is provider + endpoint + UTC day + normalized path/params. A duplicate cannot cause HTTP or a second debit.
- `GoalApiClient.get()` rejects unreserved direct calls before transport. The v2 executor remains authorized because its scheduler already reserves quota.
- RAW metadata stores reservation ID and quota cost alongside provider IDs, timestamps, hashes and provenance. `ProviderFetchRun.request_count` reflects actual/uncertain attempts, not skipped or duplicate work.
- Research remains RAW-only for domain data, but GOAL requests now use the shared database quota ledger.

## Target selection

Safe linked matches are ordered by:

1. no quality-usable API-Football statistics;
2. no complete lineup from an admitted provider;
3. South American tournament country code;
4. already-started historical matches, so derived features can respect `source_available_at` and prediction cutoffs.

Statistics with usable API-Football coverage and lineups with an existing complete XI are skipped before quota reservation. An explicit recollection requires both `--refresh` and a non-empty `--refresh-reason`; the reason is persisted in run/reservation metadata.

## Safe production rollout

Keep `magicscore-goal.timer` disabled throughout deployment and acceptance.

1. Deploy the reviewed commit and run the `provider_data` test suite against a disposable PostgreSQL database.
2. Install the tracked script/service/timer files, run `systemctl daemon-reload`, but do **not** enable or start the timer.
3. Run `bootstrap_goal_api` once via a transient systemd unit using `EnvironmentFile=/data/projects/football_predictor/.env`. Do not source the file in a shell. Confirm policy limit 1000, timezone UTC, reserve 1 and the printed `ledger_complete_from`.
4. Validate, then import the 2026-10-09 ledger. The first command is read-only; the second writes only quota accounting rows:

   ```text
   manage.py import_goal_research_quota_ledger /data/staging/magicscore_provider_v22/daily_research_2026-10-09/goal_api/request_ledger.ndjson --date 2026-10-09
   manage.py import_goal_research_quota_ledger /data/staging/magicscore_provider_v22/daily_research_2026-10-09/goal_api/request_ledger.ndjson --date 2026-10-09 --commit
   ```

5. Independently verify the imported 2026-10-09 window has exactly 1,000 units and that rerunning the import reports only duplicates.
6. Wait until the printed `ledger_complete_from` UTC cutoff. Before it, collectors must fail closed with `goal_quota_remaining_unknown`.
7. Independent acceptance should inspect a mock-transport run, target ordering, RAW/provenance, reservation/metric linkage and a forced 429. Only the accepting operator may authorize a small manual real-HTTP canary.
8. Enabling the timer is a separate operator decision after acceptance; it is not part of this change.

Use `systemd-run --wait --pipe --uid=karabass --working-directory=/data/projects/football_predictor --property=EnvironmentFile=/data/projects/football_predictor/.env ...` for manual management commands that need the production environment. This lets systemd parse the environment file without shell evaluation.

## Rollback

1. Keep/return `magicscore-goal.timer` to disabled and stop any active GOAL service.
2. Restore the prior service/script files and deploy the parent commit.
3. Do not delete quota reservations, debits, metrics or imported 2026-10-09 history; they are audit evidence and prevent accidental double spending.
4. If old code must remain deployed temporarily, set the GOAL provider or quota policy disabled in an audited maintenance action so direct legacy traffic fails closed.
5. No schema migration was added, so code rollback needs no database migration rollback. Re-enable nothing until an operator has re-established a single authoritative quota path.
