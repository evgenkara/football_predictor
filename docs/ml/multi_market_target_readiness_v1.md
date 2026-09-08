# ML-007A — Multi-market target readiness V1

Status: `MULTI_MARKET_TARGET_READINESS_AUDIT`. Verdict: **BLOCKED_SCORE_SEMANTICS**.
All eight candidates are blocked. No target registry is registered and no model is fitted.

## Authoritative score semantics

The inspected project code establishes the following mapping, without establishing a
regulation-time betting contract:

| Source | Finding |
| --- | --- |
| `football/models.py`, `Match` | Nullable integer `home_score` / `away_score`, generic status, raw JSON. No separate regulation, extra-time or penalty scalar score fields. |
| `data_collector/api_football/global_collector.py`, creation / `_refresh_match` | Copies provider top-level `goals.home` / `goals.away` directly. Does not select `score.fulltime`, subtract extra time or adjust penalties. |
| Same file, `STATUS_MAP` / `_canonical_status` | `FT`, `AET`, `PEN` all become `finished`; `AWD` becomes `awarded`; `WO` becomes `walkover`. |
| Same file, `_base_fixture` / `_store_detail_rows` | Preserves supplied score and original status in raw fixture JSON. Does not guarantee component completeness. |
| `data_collector/management/commands/backfill_api_football.py` | Legacy new matches also copy top-level goals; existing canonical matches can be linked. Provider identity is not exclusive score provenance. |
| `data_collector/management/commands/normalize_api_football_global.py` | Normalizes statistics into `MatchStatistics`, preserving `raw_source`; does not establish regulation scores on `Match`. |
| `predictions/services/global_dataset.py` | Copies canonical scores into goal targets and computes binary labels from those scores. |

The precise provable interpretation is **provider top-level goals copied into shared
canonical fields**. The code does not prove these are always regulation scores, or
exactly how the provider includes extra time or penalties. No claim that penalties
are included or excluded is justified by this mapping alone. No live provider request,
raw database payload inspection or external documentation lookup was performed.

Existing prediction targets describe these canonical outcomes. Betting settlement
targets require an explicit score period (here: regulation including stoppage time,
excluding extra time and shootouts) and a special-match policy. Even a verified
regulation score is not a complete bookmaker settlement contract for awarded,
abandoned or otherwise exceptional matches.

## Existing development dataset

`datasets/ml003b_core_train2020_2023_validation2024.csv` and its `.report.json`
were inspected at **header and metadata level only**. Metadata reports 708,312 rows,
565 columns, 538 feature columns, and the period 2020-01-01 through 2024-12-31.
The body row count was not independently verified.

The export already has `target_home_goals`, `target_away_goals`, total goals and all
eight candidate binary labels. It lacks original provider status, regulation score
components and score-source provenance. Existing labels cannot be reinterpreted as
safe betting targets. The dataset was not rebuilt or modified.

## Eligibility and special matches

Reuse ML-001 `SCORED` / `CORE` and ML-002 `_queryset` / `_is_target`: canonical
`status=finished`, non-null nonnegative scores, present distinct teams, tournament
and season present, season belonging to tournament, API-Football external mapping
present, and kickoff in `[2020-01-01, 2025-01-01)` for this research track.

This includes canonical `finished` matches originally tagged `AET` / `PEN`. The
CSV cannot identify these separately. `AWD` / `WO` are outside the current finished
universe when mapped by the global collector. This is code-level eligibility;
the audit does not certify actual stored statuses or raw payload completeness.
No new finished universe or exclusions were introduced.

## Readiness and unavailable statistics

| Candidate | Ready | Eligible rows / positive rate |
| --- | --- | --- |
| BTTS | No | Unavailable |
| Over/Under 1.5 | No | Unavailable |
| Over/Under 2.5 | No | Unavailable |
| Over/Under 3.5 | No | Unavailable |
| Home Over/Under 0.5 | No | Unavailable |
| Home Over/Under 1.5 | No | Unavailable |
| Away Over/Under 0.5 | No | Unavailable |
| Away Over/Under 1.5 | No | Unavailable |

For every candidate the JSON explicitly records eligible rows, missing source rows,
invalid scores, negative scores, ambiguous semantics, class counts and positive rate.
Missing regulation/status source columns affect every metadata-reported row.
`semantics_unverified_rows=708312` is not an assertion that all those matches had
extra time. Actual ambiguous-match counts are undetectable from this CSV schema.
Invalid/negative score counts are `null` because no outcome rows were read.

Per-target class balance for 2020, 2021, 2022, 2023, 2024 and overall 2020–2024 is
explicitly unavailable. Tournament counts and top competition / top 5 / top 10
shares are also unavailable for a safely-defined target population. These are
not zero counts and do not demonstrate global coverage. No performance filtering
or balance-based market selection was performed.

## Minimal future ML-002 extension — not implemented

A separate version needs original provider status, traceable raw fixture source,
verified home/away regulation scores and score-semantics version. Retain raw
fulltime, extratime and penalty components as audit metadata if available.
First confirm the provider's `score.fulltime` contract and raw-data availability.
Do not assume top-level goals are a fallback for missing regulation components.

Retain CORE eligibility and explicitly decide whether AET/PEN matches with verified
regulation components are included. Otherwise document their semantic exclusion in
the new version. AWD/WO remain outside finished eligibility. Reject missing,
noninteger or negative regulation scores. Preserve raw responses unchanged.
No normalization, collector, schema, migration or ML-002 builder changes are made here.

Only after this blocker is resolved may
`global_api_football_market_targets_v1` receive executable specifications with
formulas, class labels, required columns, semantic dependency and status.
It is currently a **proposed identity**, not an active registry. Integer Asian
totals, pushes and handicaps remain out of scope.

## Holdout and leakage safety

The audit checks export metadata dates with a timezone-aware hard guard before
opening the CSV header. Dates before 2020 or at/after 2025 are rejected. It never
iterates CSV data rows, even if metadata incorrectly describes the body, so it
does not rely on metadata alone to avoid reading 2025 outcomes. Any future row
reader will need the same guard before accessing labels; none is added here.

Targets may use final match outcomes. Features may use only information available
before kickoff. The export header is checked against its metadata and target
columns may not enter feature columns. Frozen CORE/COMPACT inputs, HGB COMPACT V1,
threshold 0.75, feature recipe, freeze manifest and final holdout protocol are
unchanged. `magicscore_1x2_hgb_compact_v1` remains immutable; **2025 remains sealed**.

## Reproduction and tests

Run from the repository root:

```sh
.venv/bin/python -m predictions.services.multi_market_target_readiness
.venv/bin/python -m unittest tests.safe.test_multi_market_target_readiness -v
git diff --check
```

The audit has only standard-library imports and writes only its named JSON output.
It records source hashes for reproducibility; these identify the inspected code,
not an automatic certification of future semantics changes. There are no DB reads,
DB writes, network calls, predictions, model fits or model artifacts.

Tests inspect authoritative status/score mapping and ML-002 eligibility, test
existing ML-002 arithmetic using synthetic BTTS and all half-goal threshold
boundaries, deterministic binary classes, absent registry/push markets, period
guards, header-only access, leakage rejection, read-only execution and JSON validity.
Existing arithmetic is loaded from its AST without importing ORM code; no duplicate
production target formulas are introduced. Invalid/missing canonical score rejection
is checked against existing eligibility constants. There is deliberately no new
market evaluator to validate: target registration stopped at the semantic blocker.

## Next safe step

Resolve and authorize the separate regulation-score/provenance extension, then
repeat readiness on development data only. If safe, proceed to **ML-007B — first
BTTS / O-U 2.5 development baselines**, followed by O/U 1.5, O/U 3.5 and team totals.
That priority is conditional and is not selected by observed class balance.
ML-007B is currently blocked. Do not open 2025.
