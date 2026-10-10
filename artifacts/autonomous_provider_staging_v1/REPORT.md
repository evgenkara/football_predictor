# MAGICSCORE Autonomous Provider Collection v1 — acceptance report

Generated on 2026-10-10 from base commit `6d596c4`. This acceptance performed
zero HTTP requests, zero production writes and zero timer changes. It prepared,
but did not initialize or enable, the 72-hour staging schedule.

## Routing decision

| Provider | Staging route | Initial status | HTTP ownership / blocker |
|---|---|---|---|
| API-Football | production evidence | REUSE_PRODUCTION | both production timers active; no staging HTTP |
| BSD Football | isolated RAW | READY | 1 request/6h, maximum 4/day |
| Promiedos | production evidence | REUSE_PRODUCTION | production timer active; no staging HTTP |
| Saudi | production evidence | REUSE_PRODUCTION | production timer active; no staging HTTP |
| Highlightly | isolated targeted RAW | READY | 1 request/6h, maximum 4/day |
| GOAL API | isolated quota-managed canary | BLOCKED until cutoff | production timer inactive/disabled; maximum 5 requests total after cutoff |
| Украина ПФЛ | production evidence | REUSE_PRODUCTION | production timer active; no staging HTTP |
| J.League SFMS02 | isolated historical RAW | READY | 1 request/12h, maximum 2/day; J2/J3 only |
| BETON/Altenar | production evidence | REUSE_PRODUCTION | two production timers active; no staging HTTP |
| OddsPapi | none | BLOCKED | legacy collector writes production shadow tables and remaining quota is unknown |

The active production timers were inspected independently. GOAL was loaded but
inactive and disabled. The staging unit has a unique name and lock/output path;
it never invokes any production collector. No conflict requires a production
timer change.

## Current evidence baseline

The machine-readable daily report is `quality/latest.json`. It separates
staging RAW, production evidence, normalized observations and production
admission. At acceptance time staging counters are correctly zero because no
campaign has been initialized.

- API-Football: 7,519,085 legacy RAW, 1,511,676 external IDs and 2,752 same-day
  quota-ledger attempts at the latest snapshot.
- BSD: 29,552 production RAW, 8,372 external IDs in RAW and 180,239 safe links;
  505 safe canonical matches are not covered by an API-Football external ID.
- GOAL: 260 historical RAW, 129 safe links, 108 normalized statistics and 91
  normalized lineups. The new canary remains blocked before the UTC cutoff.
- J.League: 2,372 RAW, 2,363 safe links and 2,363 normalized statistics/lineups.
  No independently verified J1 history is present.
- PFL: 16 RAW and 166 safe links. The same-day production run made three
  requests without errors.
- OddsPapi: 2,064 historical shadow snapshots; no new request is authorized.

Safe links are not relabeled as independently verified: the current verified
counter is zero for these providers. The staging scheduler creates no identity
links and cannot promote verification.

## Special investigations

J1 is absent because the frozen SFMS02 manifest contains only tournament IDs
96/87 and the existing collector explicitly accepts only J2/J3 for 2023–2025.
SFMS02 itself remains usable for bounded historical retrieval. This campaign
continues only the audited J2/J3 manifest; J1 needs a separately reviewed
manifest and therefore causes no speculative discovery requests.

The PFL collector exposes six fixed endpoints: current calendars and standings
for First League, Second A and Second B. There is no season argument, so the
known 384-match current calendar can be monitored incrementally, but historical
season completeness cannot be claimed from this API.

The OddsPapi legacy entrypoint was found at
`predictions/management/commands/collect_oddspapi_fallback_shadow.py` in the
production tree. It is manual, production-model coupled, limited to 1xbet
fallback gaps, and may spend a fixture-board request plus batched detail
requests. It exposes no trustworthy remaining-quota value; the autonomous
configuration is consequently fail-closed.

## Safety and acceptance

The campaign deadline is fixed at initialization plus 72 hours. A tick is
bounded by 600 seconds, eight HTTP attempts, 20 MiB RAW and one GiB minimum free
space. Each staging source additionally has per-run and per-UTC-day caps.
Requests use interval-scoped fingerprints, append-only ledgers, content hashes,
atomic checkpoints and a non-blocking filesystem lock. HTTP 401/403/429 and
missing quota headers are recorded and not retried by the tick.

The supplied systemd service adds a 660-second outer deadline, `MemoryMax=768M`,
`CPUQuota=75%`, `NoNewPrivileges`, `ProtectSystem=strict`, a read-only production
tree and a single writable staging root. The timer is non-persistent and is not
installed or enabled by this change.

Operator launch commands are documented in
`docs/provider_pipeline_v2/autonomous_staging_v1.md`. Initialization requires an
explicit `--accepted-by` value. GOAL still independently requires the shared
quota manager, its own cutoff and an inactive production timer.
