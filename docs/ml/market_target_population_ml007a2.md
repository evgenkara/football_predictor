# ML-007A2 regulation-time development target population

ML-007A4 adds strict non-blocking raw-kickoff quarantine and reverse identity
SELECTs; use the [A4 operator instructions](market_kickoff_quarantine_ml007a4.md)
for current rebuild paths and classification rules. The text below records A2.

Implementation only: the production population audit has **not been run by Codex**.
No actual coverage, balance or readiness is claimed until the operator runs it.
The authoritative input is `datasets/ml003b_core_train2020_2023_validation2024.csv`
(expected 708,312 rows), in its original row order. Existing labels in this CSV are
not used. The frozen `magicscore_1x2_hgb_compact_v1` and 2025 remain untouched.

## Operator command

From the repository root on `codex-development`, with the production PostgreSQL
connection already supplied externally through libpq `PGHOST`, `PGPORT`,
`PGDATABASE`, `PGUSER`, and credential mechanisms, run:

```sh
.venv/bin/python -m predictions.services.market_target_population
```

This module does not initialize Django, read application settings, load `.env`,
call providers, fit a model or generate probabilities. The existing psycopg
requirement is used. PostgreSQL runs one repeatable-read **READ ONLY** transaction,
rolled back on exit. A read-only database account is appropriate. The transaction
lasts for the export; schedule this read workload with the operator.

Outputs (all currently ignored by repository policy):

- `datasets/ml007a2_market_targets_2020_2024.csv`
- `datasets/ml007a2_market_targets_2020_2024.report.json`
- `artifacts/ml/ml007a2_market_target_population.json`

Outputs must not already exist. For a subsequent snapshot, supply three new paths
with `--sidecar`, `--metadata`, and `--audit`. No existing file is overwritten or
removed. An interrupted/error run can leave a partial CSV; **only a completed audit
with matching hashes is usable**. Errors abort and do not claim readiness.
Exit code 2 means a completed but BLOCKED audit; zero means BTTS and OVER_2_5 ready.
A failure before report generation is an execution failure, not a population verdict.

## Source and identity

A first streaming CSV pass validates all timestamps in `[2020-01-01T00:00:00Z,
2025-01-01T00:00:00Z)` before any DB connection. Invalid/missing CSV IDs or dates
abort before extraction. A temporary local SQLite index detects duplicate IDs
without retaining 708k identities in RAM. This index never touches PostgreSQL.

Each batch (default 500, adjustable with `--batch-size`, maximum 5000) uses at most
four SELECTs: canonical identity, provider mappings, raw fixture metadata, and
approved payloads. Canonical SQL has both development boundaries. Projected raw
fixture date and response cardinality are checked before full JSON is retrieved.
Out-of-period, unparseable, multiple-response or missing-date raw sources never
reach score interpretation. No canonical score fallback is permitted.

One output row is emitted for every input row, including exclusions and duplicate
identities; duplicates block readiness. Missing canonical links, mapping aliases,
ID/kickoff mismatch and duplicate fixture sources are explicit provenance blockers.
Ordered identity SHA256 uses canonical decimal match IDs followed by LF, including
any duplicates. Source file SHA256 is verified again after extraction to detect
changes during the run. Unexpected population size blocks readiness.

## Contract and exclusions

All labels come from `market_score_source.resolve_market_score` followed by
`market_targets.market_targets`, with the existing registry recorded verbatim.
**ML-007A1 certifies FT only. AET/PEN remain unavailable**, even when their synthetic
fulltime field contains 1–1. No new status, score or hashing semantics are introduced.
Administrative/abandoned/non-final rows and existing contract ambiguities are
explicit exclusions, retained in status-class and reason counts. Unknown provider
statuses block readiness for investigation; this command never repairs semantics.

CSV booleans/targets: `1` = true/positive, `0` = false/negative, blank = unavailable.
`SAFE_TARGET` requires the contract's eligibility plus complete provenance. No raw
JSON is written. Payload hashes use ML-007A1 canonical JSON semantics, not textual
JSON byte order. Raw ID, fetched_at, canonical/provider IDs, kickoff and both contract
versions accompany labels. Pre-provenance rejections can have blank payload hashes;
the count is explicit. A safe row missing a hash or fetched_at is a blocker.

The snapshot is `PROVISIONAL_DEVELOPMENT_TARGET_SNAPSHOT`: historical backfill may
change raw records and feature history. A repeatable-read export is internally
consistent, but is not an immutable production data claim. Generation time,
runtime/RSS and git commit metadata vary; identical inputs produce identical CSV
and identity/payload hashes. JSON output prohibits NaN/Infinity.

## Audit interpretation

The eight-market audit includes global and annual class counts, coverage against
**all feature rows**, status classes, multi-reason exclusions, quality counts and
tournament top-1/5/10 concentration. A row with several semantic reasons contributes
to each reason, so reason totals need not equal excluded rows. Negative-score
counts cover all score components; non-integer regulation-score counts diagnose
`score.fulltime` without accepting it as a regulation score.

Overlap matrix `[a][b]` is `P(a=1 | b=1)` with numerator and denominator. Binary
phi/Pearson correlations use common safe rows. Zero denominators/zero variance
produce JSON null. Both matrices are **POST-MATCH TARGET ASSOCIATION, NOT
PREDICTIVE PERFORMANCE**; they are not parlay pricing or betting rules.

Readiness requires no provenance/identity/unknown-status blockers, safe rows in
all five development years, and both binary classes observed for the target.
There is no minimum positive rate or imbalance cutoff. These are structural
readiness checks, not a claim of predictive power or statistical adequacy for
any specific model. FT-only restriction and excluded coverage remain visible.
The overall READY verdict requires BTTS and OVER_2_5 individually READY.

Target columns live only in this sidecar. No feature registry, CORE profile,
COMPACT recipe, feature builder, collector, schema, V1 artifact or threshold changes.
Joining labels to features is a separate future task with explicit column selection.

## Verification and next step

```sh
.venv/bin/python -m unittest tests.safe.test_market_target_population tests.safe.test_market_score_contract tests.safe.test_multi_market_target_readiness -q
```

Tests use pure synthetic fixtures and mocked SQL, never a production environment.
Run the operator audit and inspect blockers, hashes and exclusion counts first.
Only if BTTS and OVER_2_5 are READY: **ML-007B — BTTS and Over/Under 2.5 development
baselines using the existing point-in-time feature dataset joined to a frozen
copy of this target sidecar.** No odds and no 2025.
