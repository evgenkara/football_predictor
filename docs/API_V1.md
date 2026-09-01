# Magicscore API v1

The public Magicscore API is available under `/api/v1/`. It is read-only at
this stage and represents canonical Magicscore data rather than provider
response formats.

## Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/api/v1/` | API identity and status |
| `GET` | `/api/v1/health/` | Process health without external checks |
| `GET` | `/api/v1/teams/` | Paginated canonical team catalog |
| `GET` | `/api/v1/teams/{id}/` | Canonical team detail |
| `GET` | `/api/v1/tournaments/` | Paginated canonical tournament catalog |
| `GET` | `/api/v1/tournaments/{id}/` | Canonical tournament detail |
| `GET` | `/api/v1/seasons/` | Paginated canonical season catalog |
| `GET` | `/api/v1/seasons/{id}/` | Canonical season detail |
| `GET` | `/api/v1/matches/` | Paginated canonical match discovery |
| `GET` | `/api/v1/matches/{id}/` | Canonical match detail |
| `GET` | `/api/v1/matches/{id}/predictions/` | Current official Magicscore prediction |
| `GET` | `/api/v1/matches/{id}/statistics/` | Normalized canonical match statistics |

Team responses contain `id`, `name`, `slug`, `short_name`, `country_code`, and
`gender`. Tournament responses contain `id`, `name`, `slug`, and
`country_code`. Season responses contain `id`, `name`, `tournament_id`, and a
small `tournament` summary containing `id` and `name`.

All resource `id` values are canonical internal Magicscore database IDs.
Provider identifiers, external identity mappings, raw provider payloads, and
collection metadata are intentionally excluded. API reads never trigger
provider collection.

## Matches

Match list results are ordered by `kickoff_at` ascending and then canonical
match `id` ascending. The list accepts these optional query parameters:

| Parameter | Meaning |
| --- | --- |
| `date=YYYY-MM-DD` | UTC calendar day, from 00:00 UTC inclusive to the next 00:00 UTC exclusive |
| `tournament=<canonical_id>` | Canonical Magicscore `Tournament.id` |
| `team=<canonical_id>` | Canonical Magicscore `Team.id`, as either home or away team |
| `status=<public_status>` | Public normalized match status |
| `page=<number>` | Page number |
| `page_size=<number>` | Results per page, capped at 100 |

Filters may be combined. Malformed dates, non-integer tournament/team values,
and unsupported statuses return HTTP 400. Valid canonical IDs with no matching
records return an empty paginated result. An unknown match resource ID returns
HTTP 404. Both list and detail endpoints are read-only.

Public match statuses are `scheduled`, `live`, `finished`, `postponed`,
`cancelled`, `interrupted`, `suspended`, `abandoned`, `awarded`, `walkover`,
and `unknown`. Stored legacy aliases are normalized at read time; unrecognized
stored values are represented as `unknown`. Raw provider status codes are never
returned.

A match has this compact contract:

```json
{
  "id": 123,
  "kickoff_at": "2026-09-01T18:30:00Z",
  "status": "scheduled",
  "home_team": {"id": 1, "name": "Alpha FC", "short_name": "Alpha"},
  "away_team": {"id": 2, "name": "Beta United", "short_name": "Beta"},
  "tournament": {"id": 10, "name": "Test League", "country_code": "GB"},
  "season": {"id": 20, "name": "2026/27"},
  "score": {"home": null, "away": null}
}
```

`kickoff_at` maps to the canonical match kickoff and is emitted as a
timezone-aware ISO 8601 UTC value. Web and Android clients may convert it to a
user's local timezone. All nested IDs are canonical Magicscore IDs. Provider
IDs, external mappings, raw payloads, and collection metadata are intentionally
hidden.

## Pagination

Catalog and match lists use DRF page-number pagination. The default page size is 50.
Clients may request another size with `?page_size=25`, up to a maximum of 100,
and select a page with `?page=2`.

Paginated responses contain `count`, `next`, `previous`, and `results`.
Detail endpoints are not paginated. Unknown canonical IDs return HTTP 404.

## Match statistics

`GET /api/v1/matches/{id}/statistics/` is a read-only detail endpoint using
canonical Magicscore `Match.id`. An unknown match returns HTTP 404. A known
match without supported normalized statistics returns HTTP 200 with
`available` set to `false` and `statistics` set to `null`; API reads never
trigger collection or normalization.

When available, the response contains normalized expected goals, shots,
possession, corners, offsides, fouls, cards, goalkeeping, and passing groups:

```json
{
  "match_id": 123,
  "available": true,
  "statistics": {
    "expected_goals": {"home": 1.72, "away": 0.84},
    "shots": {
      "total": {"home": 15, "away": 8},
      "on_target": {"home": 6, "away": 3},
      "off_target": {"home": 5, "away": 3},
      "blocked": {"home": 4, "away": 2},
      "inside_box": {"home": 10, "away": 5},
      "outside_box": {"home": 5, "away": 3}
    },
    "possession": {"home": 57.0, "away": 43.0},
    "corners": {"home": 7, "away": 3},
    "offsides": {"home": 2, "away": 1},
    "fouls": {"home": 11, "away": 14},
    "cards": {
      "yellow": {"home": 2, "away": 3},
      "red": {"home": 0, "away": 1}
    },
    "goalkeeping": {
      "saves": {"home": 3, "away": 5},
      "goals_prevented": {"home": 0.4, "away": -0.2}
    },
    "passing": {
      "total": {"home": 520, "away": 390},
      "accurate": {"home": 448, "away": 315},
      "accuracy_percent": {"home": 86.2, "away": 80.8}
    }
  }
}
```

Every numeric field may be `null` when the normalized source lacks that value.
Missing values are not converted to zero, estimated, or filled from another
source. Provider identities, provider IDs, raw-source links, raw payloads, and
normalization or collection metadata are intentionally hidden.

## Match predictions

`GET /api/v1/matches/{id}/predictions/` is a read-only detail endpoint using
canonical Magicscore `Match.id`; provider fixture or event IDs are not supported.
An unknown canonical match returns HTTP 404. API reads only select persisted data:
they do not run inference, load a model, collect provider data, or modify a snapshot
or publication.

A known match without an explicitly selected `PredictionPublication` returns HTTP
200:

```json
{
  "match_id": 123,
  "available": false,
  "prediction": null
}
```

Unpublished Magicscore snapshots, API-Football prediction snapshots, and
`ProspectiveBet` records do not make a prediction available and are never used as
fallbacks.

A known match whose publication selects an official Magicscore
`PredictionSnapshot` returns HTTP 200:

```json
{
  "match_id": 123,
  "available": true,
  "generated_at": "2026-09-01T10:30:00Z",
  "prediction": {
    "version": "predictions.v1",
    "markets": {
      "match_result": {
        "home": 0.52,
        "draw": 0.27,
        "away": 0.21
      }
    }
  }
}
```

`markets` preserves the validated canonical snapshot payload and may contain any
supported partial coverage of `match_result`, `total_goals`,
`both_teams_to_score`, and `team_totals`. Unsupported markets are omitted. All
probabilities are JSON numbers on the decimal `0.0` through `1.0` scale, not
percentages. The contract has no generic `confidence` field.

The response does not expose provider predictions or identifiers, raw provider
data, bookmaker odds, edge/value or betting decisions. Internal reproducibility
metadata such as model run keys, feature/calibration versions, dataset identifiers,
artifact hashes, code revisions, and data/training cutoffs is also private.
