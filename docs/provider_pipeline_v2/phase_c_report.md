# Phase C — Versioned normalization and RAW replay

Status: complete in branch; not deployed; no provider HTTP requests made.

## Delivered

- Canonical normalizers for API-Football, BSD Football, GOAL API and
  Highlightly statistics/lineups/events where the provider exposes them.
- A network-free, iterator-based replay service and command with bounded chunk
  size, checkpoint (`after-id`), optional limit, dry-run default and explicit
  `--commit`.
- Multiple normalizer versions per immutable snapshot. Existing one-to-one
  statistics/lineup relations were changed to non-destructive versioned foreign
  keys with `(snapshot, normalization_version)` uniqueness.
- Explicit normalization attempts (success/partial/empty/rejected/error),
  accepted/rejected counts, and event observations.
- Source availability timestamps and per-field provenance for statistics;
  snapshot/version provenance for lineups and events.
- Verified/safe provider-match identity gate before any normalized row is
  persisted. Unresolved snapshots are recorded as rejected rather than attached
  to a guessed match.
- `MatchStatisticsRouter` v2 now discovers active providers from capabilities,
  applies configured priority, rejects conflicted values, selects rather than
  averages, supports causal `as_of`, and returns source/version/availability
  provenance. API-Football's legacy normalized table remains supported.

## Idempotency and replay safety

Rerunning an already successful snapshot/version is a no-op. A changed
normalizer must use a new version and coexists with the old derivative rows;
the immutable RAW snapshot remains the source of truth. Replay never imports an
adapter transport and never needs an API credential. Query iteration is bounded
by `chunk_size`, so the RAW archive is not materialized in RAM.

## Schema and files

- migration `0008_providermatcheventobservation_and_more.py`;
- `provider_data/normalizers/{base,registry,api_football,bsd_football,highlightly}.py`;
- existing GOAL v3/v1 normalizers are wrapped, not duplicated;
- `provider_data/services/replay.py`;
- `provider_data/management/commands/replay_provider_raw.py`;
- `provider_data/services/match_stats_router.py`;
- extended pipeline tests.

## Verification

`manage.py makemigrations --check --dry-run`: no changes.
`manage.py test provider_data.test_pipeline_v2 --noinput -v 2`: 14/14 pass.

The added tests prove version coexistence, idempotent replay, rejection of an
unsafe match identity, ordered/provenanced event replay, conflict fallback,
provider priority and temporal `as_of`. All tests used mock/fixture payloads in
an isolated PostgreSQL test database; no API call occurred.

## Risks / operator actions

- Highlightly remains schema-adaptive because only audit samples exist; admit
  its normalizer in shadow only after fixture-based contract samples are
  reviewed.
- BSD RAW has substantial potential coverage but must be replayed into a clone
  first and audited for identity/field distributions before production.
- Existing GOAL/J.League rows can remain; migration 0008 only adds provenance
  columns and removes the per-snapshot one-to-one restriction.
- Do not run replay `--commit` against the main database until Phase E shadow
  acceptance and migration backup/rollback rehearsal are approved.
