# ML-007A3 market target provenance forensics

Verdict: **BLOCKED pending operator metadata and a new population audit**.
Codex inspected local development files only. No production DB connection, model
training, provider requests, 2025 labels or frozen 1X2 modifications occurred.

## Findings

The original sidecar and feature CSV SHA256 values match the A2 audit. The offline
scan verifies all 708,312 identities, kickoffs and external IDs in the same order.
698,803 rows are eligible; all 9,509 unavailable rows remain present.

The 201 `CANONICAL_IDENTITY_MISMATCH` rows all have timestamps in the repeated
Europe/Kiev autumn DST hour in 2020–2024. A2 compared a tuple containing a psycopg
session-zone datetime directly with the feature UTC datetime. Python's cross-zone
equality during a fold can return false for the exact same instant. Both folds
are reproduced by deterministic tests: subtraction gives zero seconds while
equality returns false. The fix converts the canonical timestamp to UTC before
exact comparison. It preserves tournament matching and every other provenance
guard; even a one-second actual difference still blocks. No tolerance was added.

This is a confirmed code defect, but the 201 production causes are **not yet
proven**. The sidecar omitted canonical timestamps/tournament IDs on those
rejections, and no production session timezone was recorded. The report therefore
counts all 201 in responsibility **F: insufficient evidence** rather than
pretending that their stored identities were verified. The DST signature is
reported separately as a hypothesis supported by all 201 feature timestamps.

The three `KICKOFF_MISMATCH` rows are:

| Feature match | Feature kickoff (UTC) | External fixture | Raw row |
| --- | --- | --- | --- |
| 856 | 2024-10-27 13:00:00 | 1208588 | 1506544 |
| 1987 | 2024-10-27 15:15:00 | 1208584 | 1508922 |
| 2826 | 2024-10-27 17:30:00 | 1208586 | 1509959 |

Their raw kickoff timestamps were not saved. Exact deltas cannot be recovered
from this snapshot; the JSON uses null, not guessed times. A2 control flow shows
these three passed canonical/tournament and sole external-link checks at export,
but fixture.id/parameters.id were not inspected after kickoff rejection. Their
calendar date alone does not prove a timezone error or provider revision.

No faulty positional join, missing provider filter or arbitrary latest-source
selection was found. Canonical PK keys drive lookups; mappings use `api_football`,
and raw rows additionally require `data_type='fixture'`. Multiple mappings or raw
sources are explicit blockers. Raw uniqueness is `(match, provider, data_type)`;
external uniqueness is `(provider, external_id)` and allows aliases per match.
The early canonical rejection masks later identity checks, so downstream linkage
must still be verified for the 201 rows after the code fix.

## Unavailable accounting

Reasons intentionally overlap. This is not an arithmetic bug. A2 now reports
unique unavailable rows, reason events, multi-reason rows and exclusive sorted
reason combinations both in JSON and console output.

| Exclusive reason combination | Rows |
| --- | ---: |
| UNVERIFIED_AET_PEN_FULLTIME_CONTRACT | 8,957 |
| HALFTIME_EXCEEDS_FULLTIME | 258 |
| CANONICAL_IDENTITY_MISMATCH | 201 |
| FT_HAS_EXTRA_TIME_OR_PENALTIES only | 77 |
| FT_GOALS_FULLTIME_MISMATCH only | 11 |
| KICKOFF_MISMATCH | 3 |
| FT_GOALS_FULLTIME_MISMATCH + FT_HAS_EXTRA_TIME_OR_PENALTIES | 2 |

Total: **9,509 rows, 9,511 reason events, 2 multi-reason rows**. The forensic JSON
records the two match IDs without scores. Semantic warnings remain unavailable;
AET/PEN policy is unchanged. No row was downgraded to a non-blocking provenance
reason and no original sidecar/report was modified.

## Operator follow-up (not executed by Codex)

First export the missing metadata, with libpq connection/credentials supplied
externally, using a read-only account:

```sh
.venv/bin/python -m predictions.services.market_provenance_forensics \
  --export-metadata artifacts/ml/ml007a3_operator_metadata.json
```

This explicit mode uses the existing read-only repeatable-read transaction and
rollback. It validates development feature dates before connecting. It selects
canonical development identity, session timezone, forward/reverse external links,
and scalar raw fixture IDs/dates/cardinality (including any original raw row ID
retained by A2, even if subsequently relinked). It never selects full JSON, scores,
labels or status. Raw dates are metadata even if a misattachment is outside the
development interval. No hashing of projected metadata is substituted for the
ML-007A1 full-envelope SHA256: the original missing hashes remain null.

Then generate a **new** enriched forensic report offline:

```sh
.venv/bin/python -m predictions.services.market_provenance_forensics \
  --metadata artifacts/ml/ml007a3_operator_metadata.json \
  --output artifacts/ml/ml007a3_market_provenance_forensics_enriched.json
```

The export is a later snapshot, not proof of historical link changes. Compare
original raw row IDs with current attachments. Different external/canonical/raw
identities need a separate data-integrity investigation; this task authorizes no
DB, collector or normalization repair. Provider replacement or schedule revision
requires authoritative historical evidence, not merely unequal timestamps.

Because a safe code-only comparison fix was made, rebuild A2 to new paths:

```sh
.venv/bin/python -m predictions.services.market_target_population \
  --sidecar datasets/ml007a3_market_targets_2020_2024.csv \
  --metadata datasets/ml007a3_market_targets_2020_2024.report.json \
  --audit artifacts/ml/ml007a3_market_target_population.json
```

Existing files are protected from overwrite. Check ordered population identity,
all newly exposed provenance blockers, raw IDs/hashes and the three exact kickoff
deltas. If metadata proves a schedule revision, a future rule must establish
exact fixture identity and preserve the pre-match feature cutoff before allowing
that revision. No such rule is implemented here.

Only a verified rebuilt audit with BTTS and OVER_2_5
`READY_FOR_DEVELOPMENT_MODELING` and overall `READY_FOR_MULTI_MARKET_BASELINES`
permits **ML-007B**. A current corrupted identity remains blocking; no repair to
stored data can yet be prescribed from the available evidence.

## Reproduction and tests

Default execution is offline and writes a new JSON file exclusively:

```sh
.venv/bin/python -m predictions.services.market_provenance_forensics
.venv/bin/python -m unittest \
  tests.safe.test_market_provenance_forensics \
  tests.safe.test_market_target_population \
  tests.safe.test_market_score_contract \
  tests.safe.test_multi_market_target_readiness -q
```

The report records every blocking row, including unknown fields explicitly. It
contains no raw payload dumps or scores. Tests use synthetic fixtures and mocked
SELECTs, exercise both DST folds, true identity/time differences, overlapping
reasons, preserved population, fail-closed AET/PEN, 2025 guards, rollback and
JSON validity. No production population rebuild is claimed.
