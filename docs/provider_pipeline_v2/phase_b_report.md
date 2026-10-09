# Phase B — Quota control and dry-run scheduling

Status: complete in branch; not deployed; production schedules unchanged.

## Delivered

- Declarative adapter contract and registry with API-Football, BSD Football,
  GOAL API and Highlightly endpoint/capability/cost definitions.
- Database-configurable provider endpoints and quota policies scoped globally,
  per endpoint and/or per collection lane (`live`, `prematch`, `historical`).
- Calendar minute/hour/day and true rolling-window enforcement.
- Independent unlimited windows, so an unlimited daily plan never removes
  shorter rate limits.
- Transactional reservations and immutable debit rows. Policy rows are locked
  in deterministic order; every applicable boundary must allow the request.
- Conservative unknown-quota stop, pre-transport charging, critical reserve,
  idempotency, trusted downward header observations, and 429 cooldown from
  `Retry-After`.
- Persistent deduplicated task queue with lease/checkpoint fields and a
  provider-neutral adaptive scheduler.
- Read-only `plan_provider_collection`; it neither reserves budget nor calls
  adapters.
- Admin surfaces for endpoints, quota policies, live windows, reservations,
  metrics and tasks.
- `sync_provider_registry` defaults to preview; `--commit` is an explicit
  operator action and creates no quota policy.

## Safety semantics

No applicable policy means deny. A lost/failed request is never refunded,
because the provider may have counted it. Headers are sanitized and only
trusted when a policy opts in. Header observations may reduce current-window
availability but never infer or persist a plan upgrade. A configured policy
change is the explicit signal that permits 100→7500 or daily-unlimited
transitions.

Existing collectors and schedules remain untouched. Their switch to the new
gate belongs to Phase D: enabling a second debit path before an atomic cutover
would itself risk false exhaustion/double accounting.

## Changed files

- `provider_data/models.py`
- `provider_data/migrations/0007_providerendpoint_providercollectiontask_and_more.py`
- `provider_data/services/quota.py`
- `provider_data/services/scheduler.py`
- `provider_data/adapters/base.py`, `registry.py`, `api_football.py`,
  `highlightly.py`, plus BSD/GOAL adapter declarations
- `provider_data/admin.py`
- `provider_data/management/commands/sync_provider_registry.py`
- `provider_data/management/commands/plan_provider_collection.py`
- `provider_data/test_pipeline_v2.py`
- `config/settings.py`, `.gitignore`

## Verification

`manage.py makemigrations --check --dry-run`: no changes.
`manage.py check`: pass.
`manage.py test provider_data.test_pipeline_v2 --noinput -v 2`: 10/10 pass.

The tests used `test_football_predictor`, applied migrations 0001–0007, tested
six concurrent database connections against a three-unit cap, and destroyed
the test database afterward. No HTTP request was made.

## Remaining risks / operator actions

- Populate and review real plan/rate policies before any transport is enabled.
- Reconcile the first v2 window with provider headers and the legacy JSON
  ledger; until that explicit handoff, legacy schedules remain authoritative.
- Do not run registry `--commit`, migrations, or scheduler claims on production
  without a separately approved shadow/cutover procedure.
