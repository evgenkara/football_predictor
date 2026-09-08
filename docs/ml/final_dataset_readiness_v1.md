# ML-006B — Final research dataset readiness gate

Model freeze and data readiness are separate gates. Protocol
`magicscore_1x2_hgb_compact_v1`, frozen at `d70143c`, remains
`FROZEN_FOR_FINAL_HOLDOUT`. Train is [2020-01-01, 2025-01-01) UTC;
final holdout is [2025-01-01, 2026-01-01) UTC. Evaluation remains locked.

The command `audit_final_dataset_readiness` first runs the existing ML-006A
verifier, validates the final lock and checks ML-002 source columns against
frozen CORE 130 and the exact ML-004C compact recipe 18 (148 total).
Any drift stops before database access. No bypass or model/dataset argument exists.
The existing verifier imports research/sklearn modules and constructs an **unfitted**
estimator to inspect parameters. Thus literal zero model imports is incompatible
with reusing that verifier unchanged. This gate never loads a model artifact,
fits, predicts, evaluates, creates a feature matrix, or invokes the dataset builder.
The V1 verifier and hashed producer sources remain unchanged.

## Why older backfill matters

`GlobalDatasetBuilder._queryset` has an upper cutoff but no lower history cutoff.
The output lower bound is applied only by `_is_target`. All qualifying canonical
finished/scored history across providers and competitions feeds state, even
without an API-Football identity. Elo consumes all that prior history recursively;
overall/venue windows of 5/10/20 and cumulative prior counts can consume pre-2020
matches. Equal kickoff results are staged until the next timestamp.
`_batches` reads API-Football `MatchStatistics`, without a raw normalization-status
filter. Its historical non-null values affect compact coverage. Repairing older
statistics can therefore change required features. Current backfilled data do
not prove historical observation/availability time.

No shorter warm-up cutoff is introduced. Backfill must reach the configured
archive start, inclusively, and be marked complete in the authoritative
`ApiFootballHistoricalCursor`. The default key is read from the existing collector
command's constant without importing its provider client. `--cursor-key` selects
an existing alternate cursor; this does not create or update state. Inclusive
total days, completed days and next date are checked against the collector's
backward date-advance semantics. Completion requires next_date = start_date - 1,
all days completed, phase complete and completed_at present. A transient state
between the last date advance and completion marker remains waiting.

## Blind audit and integrity policy

2025 is inspected only with completeness counts and kickoff bounds. No target
class distribution, exact scores, labels, features, probabilities or predictive
metrics are calculated/exported. Score predicates are used only for eligibility
and allowed anomaly counts. Error details contain IDs, kickoff, tournament and
whitelisted exception signatures; arbitrary exception text and raw JSON are never
selected. JSON contains at most 100 affected rows, an explicit truncation flag,
and complete grouped counts for TRAIN, HOLDOUT and OUTSIDE. Console omits details.

Missing or known EMPTY statistics do not block CORE or compact inputs. Pending
normalization signals mutation risk. Unresolved statistics normalization errors
before 2026 block because the frozen compact inputs depend on those historical
values. Errors after the research upper bound are reported without blocking.

Required missing relations, unknown/nonfinite kickoff, duplicate external identities
and a train or holdout period without any eligible rows block. ML-002 safely excludes same-team, season/tournament mismatch and negative
score rows and deterministically selects the first provider alias: these remain
warnings, as do large scores. Integrity is checked both in the requested range
and in prior history used by the builder. Null kickoff is necessarily unassignable
to a calendar range; it is counted in prior-history diagnostics. Missing raw
fixture counts are reported but are not a new ML-002 eligibility requirement.
No arbitrary date or score cutoff is invented.

## Verdicts and stability

- `BLOCKED_BY_PROTOCOL_DRIFT`: freeze/lock/schema/recipe verification failed; no DB audit.
- `BLOCKED_BY_DATA_INTEGRITY`: required integrity fails, including missing/inconsistent cursor.
- `WAITING_FOR_HISTORICAL_BACKFILL`: coherent archive is not yet complete.
- `READY_FOR_FINAL_SNAPSHOT`: all diagnostics available, no blockers, complete archive and LOW observed mutation risk.
- `UNKNOWN`: required diagnostics unavailable or complete archive still has ACTIVE/UNKNOWN mutation risk.

Precedence is protocol drift, known integrity blocker, incomplete backfill, then
readiness. Unavailable diagnostics prevent READY. State is read before and after
queries; change, pending normalization or a collector update within 15 minutes
signals ACTIVE. The 15-minute window is an activity heuristic, never a historical
warm-up cutoff. LOW means no observed signal, not proof of global DB immutability:
other writers can exist and this audit does not inspect processes or stop them.

Queries run in short read-only PostgreSQL transactions with 15s statement timeout,
1s lock timeout and 120s query budget. Failed diagnostics expose only safe error
classification/SQLSTATE and make readiness unavailable. Counts stay in SQL;
annual train counts use five timestamp ranges rather than full archive year sorts.
SQLite is accepted only with test settings. No migrations or database writes occur
inside the audit. The sole output write is the JSON report under `artifacts/ml`.

ML-006C must extract from **one stable logical database state**: A. completed
backfill plus stable DB; or later B. an explicitly consistent PostgreSQL snapshot /
repeatable-read extraction. ML-006B does not implement extraction snapshot mechanics.
READY is permission to review/scope ML-006C, not authorization to build or evaluate.

## Operator execution

Use the development worktree and installed environment with production PostgreSQL
settings already supplied externally. Do not copy/link/read the production `.env`.
The default report is `artifacts/ml/ml006b_final_dataset_readiness.json`; subsequent
audit runs replace this report only. A report generated during implementation is
explicitly preflight-only / UNKNOWN because Codex must not query production here.

```sh
.venv/bin/python manage.py audit_final_dataset_readiness --settings=config.settings
```

This command performs read-only DB diagnostics and writes the local report. It
never starts/stops collectors, calls providers, builds a dataset or evaluates 2025.
