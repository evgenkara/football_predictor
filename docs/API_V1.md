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

Team responses contain `id`, `name`, `slug`, `short_name`, `country_code`, and
`gender`. Tournament responses contain `id`, `name`, `slug`, and
`country_code`. Season responses contain `id`, `name`, `tournament_id`, and a
small `tournament` summary containing `id` and `name`.

All resource `id` values are canonical internal Magicscore database IDs.
Provider identifiers, external identity mappings, raw provider payloads, and
collection metadata are intentionally excluded. API reads never trigger
provider collection.

## Pagination

Catalog lists use DRF page-number pagination. The default page size is 50.
Clients may request another size with `?page_size=25`, up to a maximum of 100,
and select a page with `?page=2`.

Paginated responses contain `count`, `next`, `previous`, and `results`.
Detail endpoints are not paginated. Unknown canonical IDs return HTTP 404.
