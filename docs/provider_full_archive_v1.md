# Magicscore full-fidelity football provider archive — v1

**Status:** GitHub development only. Does not deploy collectors or change product/model serving.

**Scope:** API-Football v3 and BSD Football v2 (not BSD's other sports).
**Retrospective date filter:** 2026-10-01 onwards (UTC for both sources). The running collector automatically seeds all dates since the cutoff on startup and extends the source-date window at each UTC midnight; no manual daily seeding required.

## Why this replaces narrow collectors

The previous `web.TeamRoster` population was a *projection* of 36
verified rosters, not the full API-Football player universe. The source
provides profiles, seasons, fixture players, transfers, referees and venues
outside that projection. Full-fidelity ingestion must never depend on
canonical IDs, a fixed serializer or current product coverage.

## Tables (provider_data migrations 0007–0008)

1. `ProviderArchiveTask`: durable provider-native GET path + complete
   parameters, SHA256 identity, priority, entity ID, Oct-1 source scope,
   status, retry timestamp and attempts. Unique per provider+GET.
2. `ProviderArchiveReceipt`: append-only **complete HTTP response body
   bytes** (gzip in PostgreSQL BYTEA), SHA256, exact original byte length,
   HTTP status, sanitized headers, request parameters, UTC observation time,
   latency, error, and provenance. Empty responses, HTTP 400/403/429 and
   transport failures are recorded too. Multiple identical responses are
   separate observations.
3. `ProviderArchiveEntityObservation`: optional, indexed JSONB view of
   complete source-native player/team/league/venue/referee/coach/event
   objects, linked to original receipt, provider-native ID and observation
   time. No field whitelist; source keys remain unchanged.
4. `ProviderArchiveDayUsage`: UTC-day counters for actual archive HTTP attempts, source-reported daily remaining/limit, and the combined live allowance of 500 GETs/day across both providers.
5. Existing `ProviderRawSnapshot` and normalized data remain untouched.
   Prior observations are not rewritten or misrepresented as newly observed.

No fabricated October 1 observation timestamp is written for backfilled data.
`source_since` marks a *source selection filter*; `observed_at` is
the actual time the HTTP response arrived. Old HTTP wire bytes that were
not saved before today cannot be recovered from today's API replies.

## Coverage families

### API-Football (https://www.api-football.com/documentation-v3)

* Reference: timezone, countries, leagues, league seasons, team countries,
  bookmaker lists, bet lists.
* League/season: teams, standings, fixtures, fixture rounds, injuries,
  player leaderboards, referee strings in match records, full paginated player populations. API-Football has no `/referees` endpoint.
* Clubs and people: team squads, team statistics, season player profiles,
  coach career, venues, transfers, trophies, sidelined, height, weight,
  nationality, photos as source URLs, injuries.
* Fixtures: daily fixtures since 2026-10-01, live fixtures,
  events, lineups, match and player statistics, predictions,
  odds and live odds, head-to-head, referee and venue information.
* API `paging.current/total` is followed until the provider says complete.
  Errors are not mistaken for an empty successful page.

### BSD Football v2 (https://sports.bzzoiro.com/docs/football/)

* Complete global lists: leagues, teams, players, managers, referees,
  venues, events, World Cup squads, TV channels, broadcasts, social,
  transfers, predictions, odds and bookmakers.
* Entity details/subresources: club squad/form/fixtures/social, player
  biography/stats/transfers/career/national-team/social, coach career and
  matches, referee match log, venue competitions.
* Match detail plus all published 13 subresources: stats and xG shotmap,
  lineups, incidents, per-player statistics, h2h, odds and comparison,
  Polymarket, model prediction, metadata, availability, TV and social.
* League seasons/standings/scorers/assists/cards/fouls/best XI/venues.
* Global transfers ledger and routes.
* Dynamic **`/api/schema/`** is archived. Any undocumented parameter-free
  GET route is queued automatically; known path-template endpoints can be
  instantiated from exact entity IDs. Required query parameters still
  require a supported value rather than a guessed request.
* BSD `next` pagination is followed, including large player catalogs.

## Run on the local machine (no external HTTP by default)

```bash
cd /data/projects/football_predictor
source .venv/bin/activate
python -B manage.py migrate provider_data
python -B manage.py collect_provider_full_archive --provider all --seed --apply --since 2026-10-01
python -B manage.py collect_provider_full_archive --provider all --status

# Opt-in to unlimited local scheduler work; rate-limit responses end each run:
python -B manage.py collect_provider_full_archive --provider bsd_football --run --apply --max-requests 0
python -B manage.py collect_provider_full_archive --provider api_football --run --apply --max-requests 0
```

`--apply` is mandatory to enqueue or issue network requests.
`--max-requests 0` has no artificial archive backfill cap. The **real upstream daily remaining** is parsed from API-Football `x-ratelimit-requests-remaining` and BSD's `RateLimit` header. A global **500 attempted live requests per UTC day** is shared across API-Football and BSD archive workers; 250 potential live requests are protected in each provider account until 23:50 UTC, when unused headroom is released to backfill. The default spacing 0.5s also respects upstream rate/burst rules.

API-Football's existing local quota ledger is synchronized by the installed local systemd unit (including archive charges) to avoid starving or freezing legacy collectors. In-process tests never use that live file.
When a provider returns HTTP 429, every call's raw response is saved and
the provider is globally held until Retry-After. Access-denied endpoints
remain recorded as 401/402/403, not silently treated as success. No attempt
is made to bypass a provider's subscription entitlements.

Old production collectors and their quotas have not been silently disabled
or altered. This new offline-first full-archive pipeline is independent and
should replace production jobs only after successful integration tests.

## Operational and scientific limitations

* Historical fixture expansion is limited to **kickoffs on/after 2026-10-01**. Related season/player biographies may contain older context, but should not be treated as historic live observations.
* Retrospective match details may still be obtainable from October 1,
  but **historic intra-match live odds and previous price changes generally
  cannot be reconstructed** if never captured. API-Football's pre-match odds
  have a seven-day look-back; live odds retain no history. Expired odds and per-fixture historical live-odds polling are excluded; global live odds and live fixtures refresh every 600 seconds.
* A provider may return an empty result or deny an endpoint by league,
  feature coverage, plan or HTTP status. Store that receipt, report its
  status, and do not invent missing values.
* Identically named players or teams across providers are NOT automatically
  mapped together. Source native IDs and full provenance always remain.
* Stadium/coach/player photographs are stored as original URLs/JSON; bulk
  media CDN downloads are a separate content and licensing operation.
* Collection can produce millions of task rows and large PostgreSQL BYTEA
  volumes. Track local disk, backups and PostgreSQL bloat before operating
  unattended; production VPS has intentionally not been switched over.
* Existing provider RAW can be consulted at its original `fetched_at`.
  Do not copy it into a new wire-receipt table and falsely claim the original
  HTTP bytes were retained if only parsed JSON was preserved.

## Single release gate

```bash
python -B manage.py check
python -B manage.py makemigrations --check --dry-run
python -B manage.py test provider_data.test_complete_provider_archive --noinput
MAGICSCORE_WEB_EXPECTED_REF="$(git rev-parse HEAD)" bash scripts/build_web_only_candidate.sh
```

Only a clean full gate permits migration and local collection. No production
cutover or implicit HTTP is part of this delivery.
