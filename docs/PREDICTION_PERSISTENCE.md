# Magicscore Prediction Persistence (FP-007)

## Boundary

FP-007 implements storage and selection for future approved Magicscore inference.
It does not select or run an official model, train or calibrate anything, generate a
forecast, or expose a REST endpoint.

The boundary is provider-neutral:

```text
approved inference output
        ↓
PredictionSnapshot
        ↓
PredictionPublication
        ↓
prediction application/API layer (future)
```

`ApiFootballPredictionSnapshot` remains external benchmark data.
`ProspectiveBet` remains a downstream odds/value strategy record. Neither is queried
as a fallback by official snapshot selection.

## Snapshot identity and timing

`PredictionSnapshot` references canonical `football.Match.id` with `PROTECT`. It has
no provider fixture identity and stores no provider response, odds, value decision,
or generic confidence field.

Every row carries explicit immutable identity:

- `model_run_key`, `model_name`, and `model_version`;
- `feature_version`;
- nullable `calibration_version`, where SQL `NULL` means deliberately uncalibrated;
- `code_revision`;
- optional paired `artifact_version` and SHA-256 `artifact_hash`;
- optional `training_dataset_id` and `training_cutoff_at`; and
- `generated_at`, `data_cutoff_at`, and persistence audit `created_at`.

Meaningful non-empty identifiers are required. Artifact version/hash values must be
present together. The database and model validation enforce
`training_cutoff_at <= data_cutoff_at <= generated_at` when the training cutoff is
present. All supplied timestamps must be timezone-aware.

The unique identity `(match, model_run_key, data_cutoff_at)` treats an exact resolved
run at one data cutoff as one deterministic snapshot while allowing the same model
family/version to produce historical snapshots at different cutoffs.

## Immutability and publication

Snapshot rows are append-only. The model rejects ordinary saves of an existing row,
and creation/publication services never overwrite a prior payload. A new inference
result creates a new snapshot.

Current official selection is kept out of snapshot identity. A separate
`PredictionPublication` has one pointer per canonical match and a one-to-one pointer
to its selected snapshot. Publishing a replacement updates only this pointer; both
old and new snapshots remain unchanged. Publishing locks the canonical match row in
a transaction, and one-to-one database constraints prevent two current pointers for
one match. No distributed lock is used.

All snapshots enforce `data_cutoff_at <= generated_at`. The strict pre-match rule
`data_cutoff_at < match.start_timestamp` is enforced when a snapshot is published,
not for every stored row. This permits explicitly internal historical/research
snapshots without weakening the official pre-match invariant.

The query service returns the snapshot referenced by `PredictionPublication`, or
`None`. It does not calculate on demand and does not inspect provider or betting
tables.

## Market schema v1

`markets_schema_version` is a required typed column. FP-007 supports exactly
`markets.v1`; the JSON payload does not duplicate the schema version.

The allowed optional top-level namespaces are:

- `match_result`: exactly `home`, `draw`, and `away`;
- `total_goals`: canonical non-negative half-goal lines containing exact
  `over`/`under` pairs;
- `both_teams_to_score`: exactly `yes` and `no`; and
- `team_totals`: `home` and/or `away`, each containing canonical half-goal lines and
  exact `over`/`under` pairs.

Unknown v1 namespaces and team sides are rejected deliberately so spelling mistakes
cannot become canonical data. Partial market coverage is allowed: namespaces and
lines that were not produced are omitted. An emitted namespace, line, or probability
cannot be `null` or empty. A legitimate numeric probability of zero remains valid
and is distinct from unavailability.

Every probability must be a JSON number, excluding booleans, and must be finite and
within `[0, 1]`. Complete 1X2 and binary groups must sum to one with absolute
tolerance `1e-6`. Validation rejects invalid payloads and never silently normalizes
or fabricates values.

## Service surface

`predictions.services.snapshots` provides:

- `validate_markets_payload` for deterministic domain validation;
- `create_prediction_snapshot` for validated append-only creation and optional
  atomic publication;
- `publish_prediction_snapshot` for explicit transaction-safe current selection;
- `get_official_prediction_snapshot` for canonical-match-only selection; and
- `get_official_prediction_snapshots` for the equivalent read-only bulk selection
  keyed by canonical Match IDs, avoiding per-match publication queries.

Future inference and API work must use this boundary rather than adding model logic,
provider calls, or strategy calculations to presentation code.
