# BSD Targeted Enrichment v1 — dry-run report

Generated at 2026-10-11T10:00:00Z from a PostgreSQL transaction with
transaction_read_only=on. No HTTP request, database write, production-table
write, service install or timer change was made.

## Frozen scope

- 24 settled canonical matches.
- 24/24 BSD links pass is_safe under bsd_global_identity_v3.
- 0/24 links are manually verified, so all findings remain shadow evidence and
  are not production-admitted.
- Every row freezes the canonical match ID, BSD event ID, API-Football fixture
  ID, kickoff, team names, resolution evidence and per-capability gap status.
- Manifest SHA256:
  6e504064cbe27f3639ac348de42de403f883afa0917fd4e10505a4102f72226d.

## Offline-first result

All 96 capability responses for this targeted sample already exist in
ProviderRawSnapshot; the plan therefore schedules zero HTTP. They were copied
to the independent append-only RAW directory as 96 payloads plus 96 sanitized
metadata receipts. Replaying them shows distinct real increments over
API-Football:

| Capability | Incremental matches |
| --- | ---: |
| Team statistics | 7 |
| Actual source-supplied two-sided xG | 0 |
| Lineups | 9 |
| Events/incidents | 23 |
| Player statistics (reported separately) | 9 |

xG is zero because none of these stored statistics responses contains an
actual numeric xG value for both teams. Nested or estimated xG markers are
explicitly rejected. These are post-match facts only and are ineligible as
pre-match model features.

## Quota and activation

The quota gate is BLOCKED: total_account_quota_unconfirmed. This is expected:
no same-day evidence establishing the provider account's total limit,
remaining units, reset, and complete producer set was supplied.

Future HTTP remains disabled unless an operator explicitly passes both
--execute and --http-approved. Even then, the collector must atomically lock
the running 72-hour campaign, verify its request ledger, and append a
reservation before constructing the request. The shared staging ceiling is
four BSD requests per UTC day and the targeted collector executes at most one
request per invocation. Missing or stale quota evidence, a busy lock, a
duplicate reservation, or four existing daily attempts all fail closed.
