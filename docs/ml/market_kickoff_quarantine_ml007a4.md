# ML-007A4 unresolved raw-kickoff quarantine

Implementation and synthetic validation only. Codex did not access production
PostgreSQL or rebuild the production population. The operator-supplied A3 result
is 708,312 feature rows, 699,001 safe rows (coverage 0.9868546629), zero canonical
identity mismatches and three raw kickoff mismatches: canonical IDs 856, 1987,
2826. Their raw kickoff differs by -3,600 seconds on 2024-10-27. The forensic cause
remains **SOURCE_DATA_INCONSISTENCY**. No schedule revision, provider correction or
timezone repair is inferred. The rule does not hardcode these IDs or date.

## Strict rule

`RAW_KICKOFF_PROVENANCE_UNRESOLVED` is assigned only by the read-only population
adapter after all of the following checks in the same repeatable-read snapshot:

- Feature match ID resolves to that canonical DB match; tournament IDs agree.
- Feature and canonical kickoff agree as exact explicitly normalized UTC instants.
  Both DST folds remain supported; no tolerance, including one second, is used.
- Exactly one forward API-Football mapping equals the feature external fixture ID.
- Exactly one fixture raw source is attached to this canonical match.
- Its valid single-fixture envelope has fixture.id and request parameters.id equal
  to the mapped ID. The existing contract still requires parameters.id; missing
  parameters do not receive quarantine.
- Its raw kickoff is within development dates and differs exactly from canonical.
- Reverse external mapping returns only that match and external ID.
- Reverse raw attachment search returns only that raw ID and canonical match.
  The search checks request ID and every response element's fixture ID. It projects
  only raw/canonical IDs, including conflicting attachments outside development;
  it never loads their payloads, scores, labels or statuses.

An invalid envelope cannot downgrade a known kickoff mismatch to a semantic
exclusion. Conflicting IDs, duplicate mappings, alternate attachments and exact
feature/canonical timestamp mismatches remain hard blockers. A missing attached
raw source with the mapped fixture attached elsewhere is also a hard blocker.
The pure score adapter alone cannot establish DB identity and continues to return
hard `KICKOFF_MISMATCH` without the population adapter's evidence.

Quarantine returns before score interpretation and target derivation. The sidecar
retains its ordered row, canonical/external/raw IDs, original feature kickoff,
raw fetched_at and canonical JSON SHA256 of the unchanged raw envelope. Eligibility
is `UNAVAILABLE`, `market_target_eligible=0`, `regulation_score_available=0`, and
both regulation scores and all eight targets are empty. A future modelling join
must explicitly select only `market_target_eligible=1` / `SAFE_TARGET` rows and
validate canonical identity. An inconsistent target adapter claiming availability
for an unresolved source is blocked with
`TARGET_EMITTED_WITH_UNRESOLVED_PROVENANCE`; its labels are withheld.

No feature schema, model, registry, threshold, canonical data, mappings, collector,
normalization, raw payload or 2025 holdout is changed. AET/PEN remains fail closed
(`UNVERIFIED_AET_PEN_FULLTIME_CONTRACT`, approximately 8,960 rows in the supplied
rebuild). FT extra-time/penalty presence, halftime exceeding fulltime, and
FT goals/fulltime mismatch remain semantic exclusions with no eligibility expansion.

## Audit interpretation

The report and console separate `hard_provenance_blockers`,
`quarantined_provenance_unavailable`, and `semantic_unavailable`. JSON also retains
`other_blocking_reasons` for existing unknown-status/formula failures and the
complete global `blockers` list, including population-level integrity failures.
Reason counts are marginal events; `unavailable_reconciliation` provides the
exclusive row partition. Quarantine is excluded from semantic warnings in the
forensics report as well.

A4 adds reverse metadata SELECTs for raw-kickoff candidates (two each) and missing
raw attachments (one each), beyond the original four SELECTs per batch. These
raw JSON identity searches can scan stored fixture metadata; operator runtime
must be assessed on production. Transaction isolation, READ ONLY and rollback
remain unchanged. No new indexes or migrations are proposed or applied.

Expected after an operator rebuild, **only if strict evidence still holds and no
other blockers appear**:

| Check | Expected |
| --- | ---: |
| Feature rows / sidecar rows | 708312 / 708312 |
| Ordered identity equality | true |
| Hard KICKOFF_MISMATCH | 0 |
| RAW_KICKOFF_PROVENANCE_UNRESOLVED | 3 |
| Safe rows | 699001 (never 699004 from quarantine) |
| Coverage | 0.9868546629 |

All eight targets should be `READY_FOR_DEVELOPMENT_MODELING`; overall should be
`READY_FOR_MULTI_MARKET_BASELINES`. READY is computed, never forced. Both binary
classes, all development years and existing global integrity checks still apply.
Any historical backfill change must be reconciled instead of assuming these counts.

## Operator rebuild — not executed by Codex

Use externally supplied libpq PG connection settings and credentials, preferably
a read-only DB account. From the repository root on `codex-development`:

```sh
.venv/bin/python -m predictions.services.market_target_population \
  --source datasets/ml003b_core_train2020_2023_validation2024.csv \
  --sidecar datasets/ml007a4_market_targets_2020_2024.csv \
  --metadata datasets/ml007a4_market_targets_2020_2024.report.json \
  --audit artifacts/ml/ml007a4_market_target_population.json
```

All outputs must be new; existing snapshots are never overwritten. A completed
report and matching source/sidecar hashes are required. Review the three specific
rows, empty target values, eligible count, separate reason groups and every
remaining blocker. Do not reuse partial output after an execution failure.

If rebuilt BTTS and OVER_2_5 are `READY_FOR_DEVELOPMENT_MODELING` and overall is
`READY_FOR_MULTI_MARKET_BASELINES`, the next phase is **ML-007B — BTTS and Over/Under
2.5 development baseline models**. No 2025.

## Deterministic regression suite

```sh
.venv/bin/python -m unittest \
  tests.safe.test_multi_market_target_readiness \
  tests.safe.test_market_score_contract \
  tests.safe.test_market_target_population \
  tests.safe.test_market_provenance_forensics \
  tests.safe.test_market_kickoff_quarantine -q
```

These cover ML-007A through A4 with synthetic payloads, fake SELECT results,
network traps, mocked read-only transaction rollback, exact one-second mismatches,
both DST folds, hard identity defects, quarantine without targets, preserved row
counts/identity hashes, all-market synthetic readiness, unchanged AET/PEN,
2025 rejection before source opening, JSON validity and no model training.
