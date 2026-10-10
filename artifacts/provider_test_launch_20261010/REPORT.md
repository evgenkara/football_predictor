# MAGICSCORE all providers test launch — 2026-10-10

The controlled staging cycle succeeded for eight sources without production
database writes, timer changes, or automatic production enablement. Live
canaries stayed within the requested 1–3 request bound. Stored RAW was replayed
before BSD and J.League admission; same-day production receipts were reused for
already scheduled collectors.

| Provider | Capability | Attempted requests | Success | Useful RAW | Matched IDs | Quota remaining | Blocker | Next action |
|---|---|---:|---:|---:|---:|---|---|---|
| API-Football | fixtures/results/stats/lineups/events/players/odds | 2,502 production-ledger attempts | cycle passed | 7,519,050 legacy RAW | 1,511,676 | 4,762 | duplicate test HTTP skipped | retain production schedule |
| BSD | fixtures/results/stats/lineups/events/players/standings | 2 | 2 HTTP 200 | 2 canary responses; stored replay usable | 180,239 | 7,499/7,500 | none | staging only |
| Promiedos | fixtures/results/stats/lineups/events | 2 same-day requests | 2 | 123 | 188 | n/a | duplicate test HTTP skipped | retain 4-hour timer |
| Saudi SPL | fixtures/results/player stats | 2 same-day requests | 2 | 106 | 86 | n/a | duplicate test HTTP skipped | retain 6-hour timer |
| Highlightly | quota/capability probe | 3 | 3 HTTP 200 | 3 (latest retained by content hash) | 0 canonical | 97/100 | match-quality collection not exercised today | use remaining budget only with a target plan |
| GOAL | fixtures/results/stats/lineups/events | 0 | 0 | 260 historical | 129 | unknown by design | `goal_quota_remaining_unknown`; cutoff 2026-10-11 00:00 UTC | independent acceptance after cutoff; timer stays disabled |
| BETON/Altenar | prematch odds | 1 same-day production request | HTTP 200 | immutable snapshot | 0 canonical in Provider Foundation | n/a | duplicate test HTTP skipped | retain conservative timers |
| OddsPapi | shadow odds | 0 | 0 | 2,064 historical odds snapshots | 0 audited mappings here | unknown | quota unknown; collector exists only in production tree | document quota and port/review before HTTP |
| Ukraine PFL | First/Second League fixtures/results/standings | 3 same-day production requests | 3 | 16 snapshots | 166 | n/a | live gate skipped duplicate polling | keep matchday gate; add stats/lineups only if API support is proven |
| J.League SFMS02 | J2/J3 stats/lineups/events | 3 | 3 HTTP 200 | 3 (2 retained HTML plus stored replay) | 2,363 | n/a | J1 not collected | create an audited J1 manifest before backfill |

## Coverage quality

- Ukraine PFL currently contains 384 current-calendar matches: First League
  240, Second A 72, Second B 72; 153 have finished results, 166 are safely
  linked, and zero new match IDs appeared versus the previous snapshots.
  Current official endpoints do not supply statistics or lineups. Historical
  multi-season depth is not proven, so RAW presence is not reported as complete
  coverage.
- J.League normalized/archive coverage is J2: 462 (2023), 380 (2024), 380
  (2025); J3: 380 (2023), 380 (2024), 380 (2025), 1 (2026). J1 is absent.
  Offline SFMS02 replay produced real values: shots 9–10, corners 3–8,
  free-kicks 16–13, complete 11+11 starters, 36 players, 12 events and zero
  unresolved events.
- BSD offline replay produced 30 non-null stat fields including xG 1.33–1.41,
  a complete 40-player lineup and 20 events with zero rejected events. This is
  positive sample evidence, not a claim that all 29,552 stored snapshots are
  normalized or quality-complete.

## GOAL acceptance

An isolated staging database was migrated and bootstrapped. The 1,000-attempt
2026-10-09 ledger imported once; the second import produced 1,000 duplicates
and no new debit. The window has 1,000 used units, observed remaining 0 and an
active cooldown. A pre-cutoff inspection failed closed. No GOAL HTTP request
was made and `magicscore-goal.timer` remains disabled.

Machine-readable evidence is in `inventory.json`, `canaries.json`,
`offline_replays.json`, `goal_staging/acceptance.json`, and
`staging_cycle.json`. Credentials are represented only as booleans; allowlisted
response headers and RAW bodies contain no request secrets.
