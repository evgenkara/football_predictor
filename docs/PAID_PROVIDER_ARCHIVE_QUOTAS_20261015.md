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

Live: 2,500/day is the **shared archive live-request cap** across
API-Football and BSD, with up to 2,500 of API-Football upstream capacity
protected from nonlive *archive* requests. Do not confuse this with all live
traffic: existing legacy collection consumers (M20, other odds, fixtures)
retain their own budgets and are still charged against the same
API-Football provider account. The setting does not increase polling
frequency or mandate using the full reserved allowance.

## Operators: one release gate and switch

1. Run existing offline Django integration tests for archive, product and
   legacy API-Football quota before merging this PR. No external HTTP.
2. Verify the **real upgraded** account plan, provider headers and whether
   BSD paid endpoints are actually accessible, without trying to bypass 403.
3. Check capacity on the workstation (particularly PostgreSQL data disk)
   before enabling unlimited backfill. Millions of RAW receipts and JSONB
   observations can occupy substantial storage.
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
