# Magicscore Prediction API v1 Design (FP-006)

## Status and boundary

This document proposes a future read-only contract. **The endpoint is not
implemented.** Its source will be an official, persisted, Magicscore-owned prediction
snapshot selected through an application service. An API read must never generate a
prediction or contact a provider.

**API-Football predictions are external-provider predictions, not Magicscore
predictions.** `ApiFootballPredictionSnapshot` must not be returned by this contract
or used as a fallback. Bookmaker odds, market-implied probabilities, value/EV and
`ProspectiveBet` decisions are also outside this forecast contract.

## Resource

```http
GET /api/v1/matches/{id}/predictions/
```

`id` is the canonical integer `football.Match.id`. Provider fixture/match IDs are
never accepted or returned.

### Unknown match

An unknown or invalid canonical match identifier returns HTTP 404 using the API's
standard error representation. It does not reveal provider mappings and does not
attempt collection or inference.

### Known match, prediction unavailable

HTTP 200:

```json
{
  "match_id": 123,
  "available": false,
  "prediction": null
}
```

This means no snapshot currently qualifies as the official public Magicscore
prediction. It is not an error, and it is distinct from a zero probability. The API
does not return a partial/provider substitute. Reasons for internal absence are not
part of v1 to avoid leaking operational/model detail.

### Known match, prediction available

HTTP 200:

```json
{
  "match_id": 123,
  "available": true,
  "generated_at": "2026-09-01T10:15:30Z",
  "prediction": {
    "version": "predictions.v1",
    "markets": {
      "match_result": {
        "home": 0.48,
        "draw": 0.27,
        "away": 0.25
      },
      "total_goals": {
        "1.5": {
          "over": 0.72,
          "under": 0.28
        },
        "2.5": {
          "over": 0.54,
          "under": 0.46
        }
      },
      "both_teams_to_score": {
        "yes": 0.57,
        "no": 0.43
      },
      "team_totals": {
        "home": {
          "1.5": {
            "over": 0.51,
            "under": 0.49
          }
        }
      }
    }
  }
}
```

The example demonstrates extensibility; implementation must return only markets
actually supported, validated and approved for the official model. It does not
promise all illustrated markets at launch.

## Stable market naming

| Key | Shape | Semantics |
|---|---|---|
| `match_result` | `{home, draw, away}` | Mutually exclusive full-time 1X2 result |
| `total_goals` | `{line: {over, under}}` | Full-time combined-goals market at a canonical line |
| `both_teams_to_score` | `{yes, no}` | Both teams score at least once in regulation/full-time scope |
| `team_totals` | `{home|away: {line: {over, under}}}` | Named side's full-time goal total |
| `handicaps` | Reserved future keyed structure | Must define line, side and settlement before addition; absent in current implementation |
| `exact_score` | Reserved future keyed structure | Must define sparse/tail behavior before addition; absent in current public capability |

Lines are JSON object keys using canonical decimal text such as `"0.5"`, `"1.5"`
and `"2.5"`. Markets use football-relative `home`/`away`, never provider team IDs.
The API contract must document full-time/extra-time/void settlement scope before a
new market family is released. Adding an optional market family is backward
compatible; changing an existing key's meaning requires a new contract version.

## Null, missing and availability semantics

- `available=false` requires `prediction=null` and omits `generated_at`.
- `available=true` requires a non-null prediction and `generated_at`.
- An unsupported or unavailable market is omitted from `markets`; it is not emitted
  with made-up values, zeros, or a provider fallback.
- Within an emitted market, required members are complete. For example,
  `match_result` cannot omit `draw`.
- Probability zero is valid data and never means unavailable.
- Empty `markets` cannot qualify as an available official prediction.

## Probability contract

All probabilities are JSON numbers on the decimal scale from 0 through 1. They are
finite (no NaN or infinity), never strings and never percentages. Mutually exclusive
exhaustive groups must sum to one within absolute tolerance `1e-6` at persistence and
serialization. Binary pairs follow the same rule. The system must reject invalid
snapshots before publication; the serializer must not silently repair them.

The initial contract should not include `confidence`. The repository has predicted
probabilities and calibration diagnostics, but no scientifically defined, persisted
confidence/reliability measure. In particular, the largest 1X2 probability is the
model's event probability, not a validated model-confidence score.

## Public and internal metadata

Public v1 metadata is intentionally small:

- canonical `match_id`;
- `available`;
- UTC `generated_at` when available; and
- opaque public payload/contract `prediction.version`.

Exact algorithm name, internal model version, feature schema, calibration artifact,
training dataset/cutoff, artifact hash, code revision and data cutoff remain in the
internal persisted snapshot/run manifest for reproducibility. Web/Android should not
branch on internal model implementation. A future transparency requirement may add
a deliberately stable public model label without exposing provider IDs or artifact
details.

## Application and security boundary

The future view calls a prediction application/query service. That service:

1. resolves the canonical match;
2. selects the one current official Magicscore snapshot under an explicit policy;
3. returns unavailable when none qualifies; and
4. maps validated provider-neutral markets to this contract.

It must not:

- call API-Football, SofaScore, OddsPapi, Telegram or any collector;
- run Poisson, ML, calibration or ensemble code during GET;
- return `ApiFootballPredictionSnapshot` or raw provider data;
- return provider IDs, raw features, training rows or model artifacts;
- return bookmaker odds, edges, expected value or betting decisions; or
- query a provider-owned identifier as the canonical resource key.

## Versioning and evolution

`predictions.v1` describes the public payload semantics, not the internal algorithm.
Clients must ignore unknown optional market families to allow additive expansion.
Removing/renaming existing keys, changing probability scale, changing market
settlement meaning, or making an optional field required needs an API contract
version decision. Internal model upgrades may retain `predictions.v1` when the public
meaning and invariants remain unchanged.

## Required future contract tests

Before implementation is considered complete, deterministic isolated tests should
cover:

- unknown match → HTTP 404;
- known match without official snapshot → exact available-false shape;
- known match with official snapshot → canonical ID and UTC timestamp;
- provider snapshot alone never makes a Magicscore prediction available;
- betting record alone never makes a Magicscore prediction available;
- invalid/non-finite/out-of-range or non-normalized probability payload is rejected;
- missing market is omitted while zero probability remains present;
- no database write or model/provider call occurs on GET; and
- ordering/selection is deterministic when historical candidate snapshots exist.

