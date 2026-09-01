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
