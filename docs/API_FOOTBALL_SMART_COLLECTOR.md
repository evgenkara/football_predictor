# Magicscore — API-Football priority governor (2026-10-21)

Single producer budget: authenticated **75,000 per UTC day**, shared across the
existing LIVE Match Center, odds/research consumers and the full player/archive
worker. **No new parallel API-Football collector is installed.**

## Product order and caps

| Lane | Responsibility | Hard daily cap | What it protects |
|------|----------------|----------------|------------------|
| P0 | LIVE score, events, team statistics and confirmed XIs | 10,000 | Calendar 4,000 + legacy 6,300 + safety 6,700 |
| P1 | Current/future fixtures and context | 4,000 | LIVE 10,000 + legacy 6,300 + safety 6,700 |
| P2 | Player profiles, memberships, every confirmed career season, injuries/transfers | 48,000 | LIVE 10,000 + calendar 4,000 + legacy 6,300 + safety 6,700 |
| P3 | Existing odds, research and repairs | 6,300 | All higher-priority shares and safety |
| Safety | Provider and operational headroom | 6,700 | Never spent by these lanes |

The ceilings total 75,000 and include *only* actual provider calls, not fake
credits. LIVE and calendar have priority over **unused player capacity** if
external headers reveal a shortfall. Player data therefore keep up to 48k/day,
not a false guarantee to spend 48k even when provider remaining is lower.

Both online and archive workers debit the **same file-locked ledger**. The
calendar and player categories have explicit caps in the archive debit, not
just reserve arithmetic. Previously spent calls never get refunded on error.

## Dynamic hourly work choice

The existing `plan_capacity` forecasts today's remaining busy slots, tomorrow's
calendar and actual current LIVE count. A reliable wall-clock systemd trigger
fires every two minutes; a real `fixtures?live=all` HTTP request is scheduled
only when the projected 2/4/6-minute freshness interval requires it.
Dedicated event/statistics/XI calls use verified fixture IDs, source-observation
cooldowns, and leave enough LIVE allocation for remaining projected heartbeats.
Rather than one slow detail request per tick, the queue receives 2..18
dedicated requests per tick when many matches are simultaneously LIVE, always
bounded by the original 24-request per-cycle cap, verified shared quota and
future-heartbeat reserve. Pre-match XI tasks use the remaining tick capacity.
Prematch confirmed XIs take priority in the T-75-minute window. No invented
statistics or cross-provider player IDs.

The independent full-archive worker processes calendar tasks first, then
player membership/season/season-stat tasks, with round-robin progress inside
player phases. Historic individual matches are not indiscriminately crawled
to build careers; native player-season summaries remain in scope.
BSD has an independent governor and quota; it never spends API-Football credits.

## Fail closed, fail visibly

* Require real authenticated `/status` confirmation for the current UTC day.
* Respect provider rate limits and anomaly hold; no manual quota reset.
* If P0/P1/P2 has spent its cap, stop **that lane**; do not block all other lanes.
* LIVE logs `SMART LIVE PLAN` + `LIVE CAPACITY` + `LIVE ALL RESULT`.
* Calendar timer must have a valid nonempty next UTC execution.
* Upstream empty detail response is **not** equivalent to a stopped collector.
* RAW capture, typed projection, delta transfer and VPS rendering remain
  separately observable. Product Sync is not the provider client.

## One operational release and rollback

Use the pinned `scripts/install_magicscore_smart_api_governor.sh` from PR #138.
It first checks Django regressions without provider HTTP, then applies
exact tested patches to the **two** active trees:
`/data/projects/football_predictor` and
`/data/projects/football_predictor_full_archive`. Existing systemd service
names remain unchanged. A failed patch, timer, or service verification restores
previous code and timer configuration. No VPS release, API limit changes or
database quota reset occur.

This protects the known failure modes. Upstream coverage gaps, new provider
response formats, machine outages and future changes to the subscription
remain outside what source code alone can guarantee.
