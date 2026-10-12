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

Localized display fields on match endpoints use `?lang=ru|en|uk`, followed by
the first supported `Accept-Language` value, Django's current/default language,
and finally Russian. Regional variants such as `en-US`, `ru-RU`, and `uk-UA`
are normalized. Unsupported values are skipped safely.

Canonical machine fields (including IDs, prediction outcomes, statuses,
probabilities, decimal odds, and timestamps) do not change with language.
Localized fields include `prediction_label`, `selection_label`, league
`display_name`, and league `country_name`. Existing league `name` and `country`
remain canonical/provider values; `canonical_name` and `country_code` are also
stable across languages.

### `GET /api/v1/home?date=YYYY-MM-DD&timezone=Area/Location`

Returns the matches for a calendar day, grouped into deterministically ordered
leagues. `date` and `timezone` are optional. When `timezone` is supplied, the
date is resolved from local midnight to the following local midnight in that
IANA timezone and that interval is queried in UTC. When `date` is omitted, the
current date in the requested timezone is used. With neither parameter, the
existing application-local date and timezone behavior is preserved. The
response schema is unchanged.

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

Invalid dates and timezone names return HTTP 400 with `invalid_date` and
`invalid_timezone` error codes, respectively.

### `GET /api/v1/teams/<team_id>`

Returns canonical team identity, the current league context inferred by Team
Center, up to 15 recent completed matches, up to 15 upcoming matches, and the
existing standings context for the reference league and season when available.
Match `id` values are canonical database IDs; provider fixture IDs remain in
the separate nullable `fixture_id` field.

```json
{
  "schema_version": 1,
  "generated_at": "2026-09-24T12:00:00+03:00",
  "team": {
    "id": 42,
    "name": "Example FC",
    "logo": null,
    "country": "UKR"
  },
  "league": null,
  "recent_matches": [],
  "upcoming_matches": [],
  "standings": null
}
```

`country`, `league`, and `standings` are `null` when canonical or existing
product data is unavailable. Unknown team IDs return HTTP 404 with the
`not_found` error code.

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

## Authentication and account endpoints

Phase 2 uses Django authentication through DRF Basic or Session authentication.
Authentication failures are JSON API responses; public home, match, and picks
endpoints remain anonymous.

- `GET /api/v1/me` returns the authenticated Django user and normalized product
  entitlement.
- `GET /api/v1/me/subscription` returns the effective plan, status, trial and
  renewal dates, and the deterministic feature map.

The API never returns passwords, Telegram identifiers, payment charge IDs, or
provider payloads.

## Entitlement architecture

`ProductEntitlementService` is the shared policy boundary for API, web,
Telegram, and future Android consumers. Existing Telegram subscriber state is
the FREE/PLUS/PRO source of truth; the Telegram access module delegates to the
same service. Expired PLUS/PRO access falls back to FREE, administrators receive
PRO access, and a time-limited PLUS grant without payment/subscription records
is represented as a trial/promo. Current features preserve the Telegram policy:
FREE receives limited predictions and public Official Picks, PLUS adds high
confidence access and notifications, and PRO adds all predictions and advanced
market/value capabilities.

`ProductAccount` only maps a Django user to an optional Telegram subscriber. It
stores no plan or payment state, so it does not create another subscription
system. Unlinked web/mobile accounts resolve to FREE. Telegram account-link
verification is intentionally deferred.

## Favorites

Favorite teams are private to the authenticated Django user:

- `GET /api/v1/favorites` lists favorite teams.
- `POST /api/v1/favorites` accepts `{"type": "team", "id": <team_id>}` and is
  idempotent.
- `DELETE /api/v1/favorites/<favorite_id>` deletes only the caller's favorite;
  missing and foreign records both return the same not-found response.

The entitlement service is now available to serializers, but Phase 2 does not
hide or reshape fields on existing public endpoints.

## Current limitations

Phase 2 does not issue durable mobile bearer tokens, perform Telegram account
link verification, manage payments, or add favorite leagues. Subscription
purchases and upgrades remain in the existing Telegram Stars flow. The API also
has no geolocation or pagination. League priority uses a small name-and-country
policy; unknown leagues follow the six priority competitions.
