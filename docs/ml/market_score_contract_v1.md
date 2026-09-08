# ML-007A1 — Regulation-time market score source V1

Report status: **MARKET_SCORE_CONTRACT_BLOCKED**. The implementation provides a
typed, fail-closed adapter and eight pure targets for a conservative, explicitly
verified **FT subset**. The requested complete FT/AET/PEN contract remains blocked:
available evidence does not establish AET/PEN `score.fulltime` semantics. No model
training, population extraction, ML-002 rebuild or database access was performed.

## Evidence and its limits

Inspected repository code:

| Source | Observed behavior |
| --- | --- |
| `football/models.py`, `RawMatchData` | JSON `data`, provider, data type, match FK, fetched timestamp; unique `(match, provider, data_type)`. |
| `data_collector/api_football/global_collector.py`, `_store_detail_rows` | Stores `get=fixtures`, `parameters.id`, empty errors, `results=1`, and `response=[base_fixture]`. Removes events/lineups/statistics/players from the fixture row, preserving score/status fields. |
| Same file, `_store_raw` | Updates raw rows in place. Raw ID alone is not an immutable snapshot identifier. |
| Same file, creation / `_refresh_match` | Canonical scores copy top-level `goals`, while FT/AET/PEN map to canonical `finished`. |
| `data_collector/management/commands/normalize_api_football_global.py` | Normalizes statistics with raw-source traceability; does not define regulation scores. |
| `predictions/services/global_dataset.py` | Existing features and targets remain unchanged. Canonical finished eligibility cannot identify regulation score provenance. |
| `data_collector/api_football/client.py` | Local client cache wraps the provider envelope in `data`, with endpoint/parameters metadata before it. |

Local cache inspection first read endpoint/envelope metadata, required a single
fixture response, then checked the fixture date before inspecting outcomes. Only
2020–2024 kickoffs were permitted. No production database or secrets were used.
Representative **2024** cached fixtures:

| Fixture | Date | Short / long / elapsed | goals / fulltime | halftime |
| --- | --- | --- | --- | --- |
| 1208064 | 2024-09-21 | FT / Match Finished / 90 | 3–1 / 3–1 | 2–0 |
| 1208060 | 2024-09-15 | FT / Match Finished / 90 | 1–2 / 1–2 | 1–0 |
| 1208065 | 2024-09-21 | FT / Match Finished / 90 | 1–1 / 1–1 | 0–1 |
| 1208039 | 2024-08-24 | FT / Match Finished / 90 | 4–0 / 4–0 | 2–0 |

All four had `score.extratime` and `score.penalty` objects containing null home/away
values. Cache files, respectively, under `cache/api_football_client/`:

```text
069b4097ad751c4058856359899b73fc14e55839f469ffd7e6d97f81b3e2d943.json
071968869043f90a0292f6c983c3ec7da73edc5866a536ed3159c65ed6d99b0f.json
0cf567105febbf31bc941c64f3aef7a3b7d2bc4bb2d1fe99db02bd1473cdd092.json
0e1b848d872130cf43928e5e9a5ce213372056ccfdd44f06b035daef127bd139.json
```

This is structural evidence, not a population audit. No inspected local AET/PEN
payload establishes whether fulltime excludes extra time in those states.
The provider's [official guide](https://www.api-football.com/news/post/how-to-get-started-with-api-football-the-complete-beginners-guide)
describes separate halftime, fulltime, extra-time and penalty components and
distinguishes FT/AET statuses. It does not establish the exact AET/PEN fulltime
contract needed here. The [detailed documentation](https://www.api-football.com/documentation-v3)
was not extractable with the web reader; a direct public-page request returned 403.
No authenticated provider API request or quota consumption occurred.

## Source contract

Identity: `global_api_football_market_source_v1`.

`MarketScoreSource` is an immutable label-side representation in
`predictions/services/market_score_source.py`. It records canonical match ID,
provider, external fixture ID, UTC kickoff, raw-source ID, canonical-JSON payload
SHA-256, contract version, short/long status, elapsed time, terminal classification,
and typed home/away pairs for goals, halftime, fulltime, extratime, penalty and
resolved regulation score. It exposes availability, source path, extra-time/
penalty presence, administrative classification, semantic status and reason codes.

The resolver accepts only a single `RawMatchData` fixture envelope with linked
identity supplied separately. It checks canonical and raw dates **before status or
score access**, verifies fixture/parameter IDs and exact UTC kickoff equality,
then hashes the supplied JSON for provenance. It accepts no `Match.home_score`,
`Match.away_score`, `Match.raw_data` or cache-wrapper fallback. Missing sources,
multiple response rows, API errors or identity mismatches do not produce targets.
Collection can update a raw row, but its payload hash changes.

### Current deterministic regulation rule

The FT rule is an explicit conservative interpretation supported by the observed
FT/fulltime/90 structure, not a claim that every global fixture lasts 90 minutes.
Require all of:

1. Short status `FT`, long status `Match Finished`, integer elapsed `90`.
2. Complete `score.fulltime.home/away`, strictly nonnegative integers.
3. Complete top-level goals agreeing with fulltime. They are a consistency check,
   never the selected source or a fallback.
4. Optional halftime is absent or complete and does not exceed fulltime per team.
5. Extra-time and penalty scores are absent/null, including no explicit 0–0 pair.
6. All supplied score values pass validation; booleans, floats, strings, negatives,
   malformed blocks and partially populated pairs fail closed.

Then regulation is copied **only** from `response[0].score.fulltime`, with
`semantic_status=VERIFIED_REGULATION`. Missing fulltime never falls back to goals.
Unconfirmed duration or long-status wording is ambiguous, including valid-looking
nonstandard-duration games. These conservative restrictions are visible versioned
rules, not performance filters.

**AET and PEN remain AMBIGUOUS even when fulltime is complete.** Their component
values are preserved but regulation remains unavailable. Synthetic scenarios with
fulltime 1–1, extra-time 2–1 or shootout 5–4 do not prove a provider field contract.
Successful 1–1 resolution for those scenarios is intentionally blocked pending
authoritative evidence. Never derive regulation by adding/subtracting extratime,
copying goals, or using shootout values. The meaning of extratime as cumulative
versus period-only is also not asserted by this adapter.

### Terminal classification

One immutable `STATUS_MAPPING` and `classify_status` helper own these research
classifications; canonical status normalization is untouched.

| Codes | Class | Target handling |
| --- | --- | --- |
| FT | REGULATION_FINAL | Eligible only after all score checks |
| AET | EXTRA_TIME_FINAL | AMBIGUOUS in this version |
| PEN | PENALTY_FINAL | AMBIGUOUS in this version |
| AWD, WO, CANC | AWARDED_OR_ADMINISTRATIVE | Ineligible |
| ABD, INT, SUSP | ABANDONED_OR_INTERRUPTED | Ineligible |
| TBD, NS, 1H, HT, 2H, ET, BT, P, PST, LIVE | NON_FINAL | Ineligible |
| Any unrecognized/malformed code | UNKNOWN | AMBIGUOUS |

PEN establishes shootout presence; it alone does not prove extra time occurred
(some competitions go directly to penalties). Extra-time presence uses AET or
populated extra-time components. Null presence flags never certify field semantics.

## Pure targets and registry

`global_api_football_market_targets_v1` is active **only for VERIFIED_REGULATION
under source V1**, currently the FT subset. This does not retrospectively certify
the existing ML-002 targets or replace the blocked ML-007A report.

`market_targets(source)` accepts only `MarketScoreSource`. It reads the resolved
regulation pair after checking source eligibility, returns all eight binary labels,
or returns null labels with explicit reasons. Classes use 0 for NO/UNDER and 1 for
YES/OVER. Registry entries include family, threshold, classes, formula/version,
score contract, required semantic status, source columns, `push_possible=false`
and `settlement_scope=regulation_time`.

| Target | Positive class condition, using resolved regulation goals |
| --- | --- |
| BTTS | home > 0 and away > 0 |
| OVER_1_5 / OVER_2_5 / OVER_3_5 | home + away >= 2 / 3 / 4 |
| HOME_OVER_0_5 / HOME_OVER_1_5 | home >= 1 / 2 |
| AWAY_OVER_0_5 / AWAY_OVER_1_5 | away >= 1 / 2 |

No integer Asian totals, handicap, push or void labels are implemented. Changes
that admit AET/PEN later require a new source contract/version and registry review;
do not silently change this FT-only V1 interpretation.

## Additive dataset and batch access design — not executed

Proposed `global_api_football_market_v1` composes existing point-in-time metadata
and feature rows with scalar target-source columns and the new labels. Do not
reinterpret existing `global_api_football_v1` target columns. No raw JSON blobs
enter the research CSV. Source columns are explicitly listed in
`market_targets.TARGET_SOURCE_COLUMNS` and the report.

Reuse existing CORE/finished/scored eligibility, relation checks and API-Football
mapping. Preserve semantic rejection reasons independently from canonical
eligibility. In particular, this version's FT-only subset must be reported as a
restriction of the combined finished universe.

For bounded pages (e.g. 500 canonical matches), bulk-load mappings and fixture raw
metadata. Select raw ID, match ID, fetched_at, response length and JSON fixture
ID/date **without selecting score JSON**. Reject ambiguous/multiple source rows,
conflicting external aliases, missing dates and out-of-development dates. Then
fetch `data` only for approved raw IDs in one bounded query under the **same stable
read snapshot**. Recheck identity/date in the adapter and emit scalar provenance
plus labels. A snapshot is necessary to avoid a raw update between metadata and
payload reads. This is a constant number of queries per page, not N+1.

No loader or production extraction runs in this task. The future loader must
enforce both canonical and raw `[2020-01-01, 2025-01-01)` bounds **before** payload
selection; a guard after fetching arbitrary raw JSON would be too late for sealing.
Strict timestamp mismatches may identify existing cross-provider timestamp issues;
report them instead of correcting canonical storage or assuming a tolerance.

## Feature and frozen-protocol separation

These modules live in prediction research label infrastructure and have no ORM,
collector or model-fitting imports. Features continue to use existing canonical
point-in-time history. `assert_feature_separation` rejects source columns and
target/market fields in a future feature list. Tests inspect the actual 538
point-in-time feature declarations and verify protected source hashes and the
existing freeze-manifest digest without constructing an estimator.

`magicscore_1x2_hgb_compact_v1`, HGB COMPACT recipe, threshold 0.75, normalization,
collectors, canonical models, feature registries and ML-002 semantics are unchanged.
2025 outcome rows were not inspected. Bookmaker settlement can still require
market/provider/bookmaker-specific cancellation, abandonment and administrative
policies; canonical football results alone are not that settlement source.

## Verification

```sh
.venv/bin/python -m predictions.services.market_score_contract_audit
.venv/bin/python -m unittest tests.safe.test_market_score_contract tests.safe.test_multi_market_target_readiness -v
git diff --check
```

The synthetic fixture set covers the eight requested scenarios. AET/PEN assert
unavailable with their raw 1–1 fulltime preserved, rather than claiming the requested
successful regulation resolution. Other tests cover exact target boundaries,
malformed/negative scores, explicit statuses, provenance, identity, leakage,
immutable frozen files, no DB writes/network, development guards and valid JSON.
The report generator reads only synthetic fixtures and protected code/manifest
hashes; it does not rescan operational caches or datasets.

## Next safe step

Obtain authoritative AET/PEN fulltime semantics and representative development
payload evidence before broad **ML-007A2 — build/audit 2020–2024 market-target
development population using regulation-time semantics**. Alternatively, explicitly
scope ML-007A2 to the verified FT subset with visible exclusions. Neither path
authorizes model training or access to 2025 targets.
