# Magicscore Product API v1

## Purpose

Product API v1 is the read-only JSON boundary for Magicscore clients. Phase 1
supports the web product, future Android clients, and later external API work
without coupling those consumers to database or provider payloads.

The API consumes canonical matches and existing Product Layer decisions. It
does not select, rank, or fall back between research models. Published
prospective predictions come from the stream already declared by Product Sync;
Official Picks come only from persisted `OfficialPick` records.

## Endpoints

All endpoints accept `GET` only. Both forms with and without a trailing slash
are supported.

### `GET /api/v1/home?date=YYYY-MM-DD`

Returns the matches for an application-local calendar day, grouped into
deterministically ordered leagues. The default date is the current local date.

```json
{
  "schema_version": 1,
  "generated_at": "2026-09-21T12:00:00+03:00",
  "date": "2026-09-21",
  "leagues": [
    {
      "id": 10,
      "name": "Premier League",
      "country": "England",
      "logo": null,
      "priority": 0,
      "matches": []
    }
  ]
}
```

### `GET /api/v1/matches/<match_id>`

Returns one canonical match, its published prediction and Official Pick when
available, and product-safe Match Center sections (`statistics`, `lineups`,
`events`, `h2h`, and `standings`). Missing optional data is represented by
`null` or an empty list according to the section type.

```json
{
  "schema_version": 1,
  "generated_at": "2026-09-21T12:00:00+03:00",
  "match": {},
  "prediction": null,
  "official_pick": null,
  "sections": {
    "statistics": [],
    "lineups": null,
    "events": [],
    "h2h": [],
    "standings": null
  }
}
```

### `GET /api/v1/picks?date=YYYY-MM-DD`

Returns persisted, product-approved Official Picks for matches on the selected
application-local day. It never runs the Official Picks selectors. When both
persisted product versions exist for a match, V2 is canonical and V1 is the
fallback; historical rows remain stored but are not returned as duplicate
user-facing picks.

```json
{
  "schema_version": 1,
  "generated_at": "2026-09-21T12:00:00+03:00",
  "date": "2026-09-21",
  "count": 0,
  "picks": []
}
```

Invalid dates return HTTP 400 JSON. Unknown match IDs return HTTP 404 JSON.
Raw provider payloads, research metadata, secrets, and artifact details are not
part of the contract.

## Phase 1 limitations

Phase 1 has no authentication, subscriptions, favorites, payments,
geolocation, pagination, or write operations. League priority uses a small
name-and-country policy; unknown leagues follow the six priority competitions.
