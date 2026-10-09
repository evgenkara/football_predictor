# Phase D — Product integration and controlled execution

Status: complete in branch; opt-in only; no production deployment or schedule change.

## Delivered

- `ProviderTaskExecutor`: the central scheduler can now execute any registered
  adapter without provider-specific branches. It claims/leases a deduplicated
  task, atomically reserves quota before transport, persists one append-only RAW
  receipt (including errors/429), records metrics/headers/cooldown, and advances
  the checkpoint.
- Existing provider clients are wrapped by adapters but legacy cron/systemd
  entry points were deliberately not switched. Cutover can therefore be
  performed provider-by-provider after quota reconciliation without two active
  debit paths.
- Compact `ProviderProductProjection` records for routed statistics, selected
  lineups and selected event streams. They contain canonical values and
  provenance but no provider RAW payload or credential-bearing request data.
- Projection history is append-only by content hash. `is_current` is only a
  pointer; prior projections remain available for audit.
- `source_available_at` and `data_cutoff` are explicit, and materialization uses
  causal `as_of`, preserving training/validation timing.
- Product Sync schema v6 exports current accepted/partial projections after
  canonical Match rows and imports them transactionally on the VPS.
- A separate historical projection payload/command supports additive backfill;
  every RAW section is empty.
- `report_provider_pipeline` and admin views expose quota windows, request/error/
  429/latency counts, response coverage, normalization outcomes, incremental
  coverage and queue state.

## Commands (all currently operator-only)

- `materialize_provider_product` defaults to dry-run; `--commit` stores compact
  projections only.
- `export_provider_history_product --start ... --end ... --output ...` creates a
  gzip payload with canonical dependencies and projections, never RAW.
- Existing `export_magicscore_product` includes projections after both ends run
  schema/migration v6/0009.
- `report_provider_pipeline` is read-only.

## Files/schema

- migration `0009_providerproductprojection.py`;
- `provider_data/services/{executor,product_projection,observability}.py`;
- product materialization and reporting commands;
- `predictions/services/product_sync.py` schema v6;
- `export_provider_history_product` command;
- admin and regression tests.

## Verification

`manage.py check`: pass.
`manage.py makemigrations --check --dry-run`: no changes.
`manage.py test provider_data.test_pipeline_v2 predictions.test_product_sync
--noinput -v 1`: 25/25 pass.

The executor test uses an in-memory fake adapter: reservation precedes the
response, one RAW snapshot is persisted, metrics/coverage are reported, and the
task completes. Product tests prove the projection excludes the provider RAW
shape and historical payloads have empty `football.RawMatchData` sections.

## Cutover constraints / operator actions

1. Deploy schema and code to a staging clone first; never send schema v6 to a
   schema v5 importer.
2. Populate endpoint/policy rows, reconcile current provider remaining quota,
   and run the scheduler in dry-run/shadow.
3. Stop exactly one legacy schedule before enabling its v2 executor queue.
4. Verify reservations vs provider headers and only then proceed to the next
   collector. API-Football Odds M20 remains on the legacy path until explicitly
   accepted.
5. Product history backfill must be bounded by date and imported with
   `--dry-run` first.
