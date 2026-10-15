# API-Football 75k + BSD Unlimited — safe quota cutover

**Scope:** local immutable full archive only; no VPS HTTP and no production
deployment. Existing Product Sync remains unchanged. Everything is opt-in.

## Before cutover (CURRENT defaults)

- `API_FOOTBALL_DAILY_LIMIT=7500` (shared legacy counter).
- `MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX=500` (archive-wide across both providers).
- `MAGICSCORE_BSD_UNLIMITED=0` (honor observed BSD daily remaining).
- Historical archive has no invented daily allowance; upstream header and
  provider 429/Retry-After always win.

## Only AFTER provider upgrades are active

Place **each confirmed setting** into the existing local
`/data/projects/football_predictor/.env` (do not duplicate keys):

```dotenv
API_FOOTBALL_DAILY_LIMIT=75000
MAGICSCORE_ARCHIVE_LIVE_DAILY_MAX=2500
MAGICSCORE_BSD_UNLIMITED=1
MAGICSCORE_ARCHIVE_LIVE_DETAILS=1
MAGICSCORE_ARCHIVE_FUTURE_DAYS=90
MAGICSCORE_ARCHIVE_HISTORY_EARLIEST=2020-01-01
```

API-Football: setting 75k does not mint quota. On every UTC reset the legacy
ledger still initializes conservatively at 7,500; the full archive promotes
its shared counter to 75,000 **only** when a real response advertises
`x-ratelimit-requests-limit: 75000`. Any lower real quota is respected.

BSD: `MAGICSCORE_BSD_UNLIMITED=1` is a deliberate operator confirmation of
the unlimited entitlement, not a claim inferred from stale headers. With
this flag the prior free-tier daily counter is ignored, but HTTP 429,
Retry-After, auth errors, API burst limits and permission errors still stop
collection. Previously blocked 403 endpoints are not automatically requeued.

Live: 2,500/day is a **combined cap on live HTTP calls made by this
archive across API-Football and BSD**, not a guarantee that every match
will receive all detail polls. Up to 2,500 API-Football calls are protected
from nonlive archive requests, but existing consumers (M20, other odds,
fixtures) keep their own budgets within the real account quota.

With `MAGICSCORE_ARCHIVE_LIVE_DETAILS=1`: active match score, minute and
status come from the global live endpoints every **120 seconds**; per-match
events, lineups, player/team statistics and BSD incidents are refreshed
every **600 seconds** when provider data is available. After the fixture
disappears from a successful live list, its detail tasks get one final
non-repeating fetch. API-Football live bookmaker odds use the **general** API allowance,
not the paid 2,500 live-match allocation (the 500 default remains unchanged). The live budget is a ceiling; at large
concurrency it does **not** guarantee full per-match refresh for all events.

Calendar: seed **today + 14 future days** by default, or **90 days** with
`MAGICSCORE_ARCHIVE_FUTURE_DAYS=90`; with daily refresh for future
days and five-minute refresh for the current date. On archived date tasks,
current day is processed before past dates; historical fixture
discovery runs from newest to oldest and takes precedence over the huge
general entity-detail backlog.

History: the already-captured Oct-1+ receipts are never deleted or given
false historic observation times. The optional
`MAGICSCORE_ARCHIVE_HISTORY_EARLIEST=2020-01-01` extends the calendar
backwards in 7-date chunks per hour or archive-worker restart. This may
be lowered further to 2000-01-01 later if source coverage and storage
permit, without rewriting existing results.

Complete data: every successful HTTP response is preserved byte-for-byte
in the **local** immutable gzip-RAW archive, even if the website has no
UI for it. An endpoint can be absent, empty or forbidden by the provider.
`ProviderArchiveEntityObservation` indexes only recognized native
entities; Product Sync v6 transmits those indexed entity observations
to VPS. **This does not yet guarantee that every RAW endpoint is displayed
or fully replicated to VPS.**

## Operators: one release gate and switch

1. Run existing offline Django integration tests for archive, product and
   legacy API-Football quota before merging this PR. No external HTTP.
2. Verify the **real upgraded** account plan, provider headers and whether
   BSD paid endpoints are actually accessible, without trying to bypass 403.
3. Check capacity on the workstation (particularly PostgreSQL data disk)
   before enabling unlimited backfill. Millions of RAW receipts and JSONB
   observations can occupy substantial storage. The upgraded archive worker
   fails closed when root or project volume falls below 10 GiB or 5% free.
   The PostgreSQL data directory must be checked separately if it is on
   a third filesystem.
4. Only then add the flags to the local environment and restart the **local
   full-archive units**, without restarting the website or clearing cursors.
5. Monitor `collect_provider_full_archive --provider all --status`, the
   existing source `journalctl` and `df -h`. The unchanged 0.5 s/request
   spacing, 2G RAM cap, HTTP 429 cooldown and UTC ledger remain.
6. Roll back the flags and restart only local archive units if there is an
   unexpected provider or disk condition. Preserve all raw receipts and the
   quota ledger; do not hand-edit remaining counters.

## Order-of-magnitude time with known 2026-10-15 queue

- API-Football: 751,750 pending / ~72,500 history requests per paid day
  -> **~10.4 days** theoretical, excluding any other consumers, errors and
  task discovery.
- BSD: 1,619,531 pending, 0.5 s pause per attempt -> **~9.4 days**
  theoretical at continuous 2 successful requests/s, excluding HTTP latency,
  rate-limiting, task expansion and any disk bottleneck.

These are not ETA promises. Archive expansion creates more tasks. Product
Sync transports native entity observations independently every ten minutes.

## Paid tier activation while previously blocked by LIVE_RESERVE

An existing free-plan `upstream_limit=7500`, `upstream_remaining=248`
is legitimate and must never be reset manually. The one-shot `/status`
entitlement probe is permitted through the live reserve **only** while:
the operator enabled `API_FOOTBALL_DAILY_LIMIT=75000`,
the last real observed limit was 7500 with positive remaining, the
shared quota ledger has no anomaly hold, and it is an empty-parameter
`/status` request. It is still charged and persisted as a full RAW
`ProviderArchiveReceipt`. If the provider still reports 7500, archive
backfill remains paused. A previously blocked `/fixtures?live=all`
is **not** automatically cleared or retried; inspect its HTTP/status
and application-level error separately.

API-Football Ultra's documented rate is 450 requests/minute, about 7.5/s
per account. The local API archival service is paced at one request per
1.2 seconds (about 50/minute), plus existing active collectors on the
same account. BSD Unlimited lifts daily limits but imposes a per-IP
25/s burst cap on cached endpoints; keep the current archive pacing
at one request per 0.5 seconds (~2/s). On provider 429, always honor
Retry-After. Speed settings are local systemd per-instance overrides,
not edits to `api_football_odds_m20.sh`.
