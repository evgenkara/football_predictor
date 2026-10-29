# API-Football prematch T−48

`collect_api_football_prematch_t48` is the single owner of scheduled
predictions, injuries and pre-match odds from T−48 to kickoff. It queries only
canonical API-Football fixtures inside the indexed 48-hour window and accepts
only `scheduled`, `not_started` and `upcoming` matches with one unambiguous
provider fixture ID.

## Freshness and retry contract

| Slot | Due window | Successful observation remains fresh until |
| --- | --- | --- |
| `T48` | `48h >= time-to-kickoff > 24h` | entry to `T24` |
| `T24` | `24h >= time-to-kickoff > 6h` | entry to `T6` |
| `T6` | `6h >= time-to-kickoff > 0h` | kickoff |

Every completed response, including an empty response, is an immutable row
with its exact `captured_at`, canonical match, provider fixture ID and the
kickoff used for selection. Operational state deduplicates timer wakes by
`match + kind + slot + kickoff`; a reschedule therefore creates a new state and
does not overwrite history for the old kickoff.

Empty response retry TTL is 6h for predictions, 3h for injuries and 2h for
odds. Provider/transport errors retry after 1h. Both stop after three endpoint
attempts in one slot. Provider-declared league/season non-coverage is terminal
for that slot. A quota hold stops the affected consumer without borrowing or
bypassing the shared ledger.

## Delivery and isolation

Default Full Product Sync remains schema v5 and does not include the new
sections. Only explicit `MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED=1` produces
schema v7 and transports bounded typed prediction/injury rows while excluding
their provider RAW. Public odds use the existing canonical odds ledger and its
public whitelist. API-Football predictions remain source observations: this
path never creates or updates `MagicscorePredictionSnapshot`, `OfficialPick` or
Telegram delivery records. The flag accepts only `0` or `1`; invalid values
stop export.

## Activation after acceptance

Do not run the old daily `--hours-min 6 --hours-max 30` writers and the new
command concurrently. No unit/timer is changed or activated by this PR. Apply
the accepted commit in this order:

1. Record local/VPS release SHAs and database targets. Take PostgreSQL backups
   on both hosts. On each host run `showmigrations predictions` and
   `migrate predictions 0026 --plan`; do not proceed with a pending unrelated
   migration or failed backup. Migration 0026 creates operational state and
   relaxes snapshot uniqueness to append-only receipts. Do not reverse it once
   v7 rows exist: rollback leaves the additive schema in place.
2. Keep `MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED=0` (also the default). Upgrade
   the VPS code/importer **first** while normal local sends remain schema v5;
   apply `predictions.0026` there and run the product importer regression/dry
   run. The new importer accepts legacy v5 and archive v6, but schema v7
   requires both prematch sections.
3. Install the accepted SHA in the local collector checkout, apply
   `predictions.0026`, run `manage.py check` and the offline gate. With no v7
   flag, export/import one normal payload and verify it is still schema v5 with
   no prematch sections. This is the safe intermediate state after local
   fast-forward; calendar/results delivery remains compatible with the old or
   upgraded VPS importer. Do not invoke the T−48 command yet.
4. Only after VPS code, migration and importer compatibility are verified,
   explicitly set `MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED=1` for both full
   Product Sync sender entry points. Export one schema-v7 payload and inspect
   it locally: both
   `predictions.ApiFootballPredictionSnapshot` and
   `predictions.ApiFootballInjurySnapshot` must exist. Transfer/import it only
   through the existing Product Sync lock. Accept delivery only when the
   **current systemd invocation** prints
   `PREMATCH_T48_ACK schema=7 predictions=N injuries=N result=success`.
   Generic `PRODUCT_SYNC_ACK` alone is insufficient. A v7 transfer/import or
   ACK failure stops the sender; it must not retry schema v5 automatically.
   Diagnose/repair the importer before a new operator-selected attempt.
5. For collector cutover, stop only the legacy unattended timer briefly, wait
   for `api_football_collection.lock`, and configure its service environment
   `API_FOOTBALL_PREMATCH_T48_ENABLED=1`. This keeps recent/calendar and
   historical stages but skips the three legacy prematch writers. Do not stop
   M20, Match Center or LIVE.
6. Install one local oneshot service whose `ExecStart` is
   `/data/projects/football_predictor/scripts/api_football_prematch_t48.sh`
   and one timer with `OnCalendar=hourly`, `Persistent=true` and no delay over
   one hour. Enable the new timer, then re-enable the unattended timer. Both
   scripts use the same collection lock, so a boundary collision defers rather
   than overlaps.
7. Before considering activation healthy, verify one offline/no-due cycle,
   then the first quota-authorized scheduled cycle: one JSON summary, expected
   consumers, no duplicate fresh calls, and a subsequent schema-v7 Product
   Sync current-invocation ACK. Do not bypass a quota hold for this check.

Rollback before any new writer run: disable the new timer, explicitly restore
`MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED=0` for later operator-approved v5 sends,
and restore
`API_FOOTBALL_PREMATCH_T48_ENABLED=0`. Rollback after snapshots exist: do the
same writer rollback but keep migration 0026/data; the legacy collision guard
will fail closed rather than choose between multiple T24 receipts. Roll back
the VPS application release only to an importer that safely rejects schema v7,
and pause the v7 sender until compatibility is restored.

The script sources the existing quota policy and uses its existing
`predictions`, `injuries` and `odds` consumers. It neither changes caps nor
trusts a configured 75k tier without the existing daily entitlement proof.

Known P1.3 blocker: `data_collector/api_football/paid_quota_policy.py` and the
current shell policy still describe a 10,000/day paid LIVE allocation, while
the owner policy caps LIVE at 6,500/day with a 1,000 protected reserve. This PR
does not alter that separate LIVE policy.
