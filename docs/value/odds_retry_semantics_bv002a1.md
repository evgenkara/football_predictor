# BV-002A1 — prospective odds retries

T24 remains an operational label, not timestamp truth. The default candidate
window remains 6–30 hours before canonical kickoff, inclusive. Candidate selection
is authoritative: unavailable historical rows outside that window do not trigger
requests. There is no backfill, new horizon, or schema change.

For `ApiFootballOddsSnapshot` only:

- `available=False` is a retryable placeholder. The first empty response creates
  one row with fixture identity, kickoff, capture time, hours to kickoff, complete
  raw response and zero bookmaker/bet counts.
- Another empty response leaves that entire first observation unchanged. It
  remains retryable while the match is a candidate.
- A complete nonempty response promotes the same row to `available=True`.
  Successful `captured_at` is the actual timestamp after all pages arrive, and
  is the timestamp future value research must use. `hours_to_kickoff` derives
  from canonical kickoff minus that successful capture; capture must precede
  kickoff strictly. Raw data, source update and counts become the successful
  observation's values.
- `available=True` is a terminal successful point-in-time snapshot. Subsequent
  runs exclude it before requests, without rewriting any fields.

Failed-attempt history is NOT preserved as multiple rows in this version. Empty
retries preserve the first failed observation until success replaces it; there
is no attempt table, retry count column, or last-retry timestamp.

## Atomicity and provenance

`save_odds_observation` runs after HTTP pagination completes. Within
`transaction.atomic`, `select_for_update().get_or_create()` locks the existing
row; the existing `(match, snapshot_label)` uniqueness handles concurrent
creation. Django's conflicting-create fallback also retrieves through the locked
queryset. If a competing collector committed success first, the later save returns
without changing it. Two collectors already in flight may both consume requests;
only the first committed success becomes authoritative.

Before promotion, the stored fixture ID and kickoff must agree with the
observation and the freshly read canonical match/provider mapping. Conflicting
fixture IDs or kickoff dates supplied in response rows also fail closed. Identity
and kickoff fields are never rewritten during promotion. The existing database
capture-before-kickoff constraint remains in place.

Pending selection loads existing states in one batch query, without per-candidate
existence queries. The persistence transaction re-reads provenance per observation;
no database transaction spans provider requests.

## Quota, pagination and reports

All requests retain the existing `max_requests`, daily remaining/reserve,
`before_request` and pre-kickoff guards. Retries consume normal request budget.
`_request_all_odds_pages` and its consistency checks are unchanged. Partial pages
on quota exhaustion are discarded without changing a placeholder.

Existing summary fields remain. `created` counts new rows, `available` counts
successful observations persisted (including promotions), and `empty` counts
new empty placeholders. Captured bookmaker/bet totals include promotions.
Additional odds counters, also printed by the command:

- `retry_candidates`: unavailable rows in the initial candidate batch, before coverage.
- `retry_attempted`: those candidates consuming at least one odds request; counts
  fixtures, not pages or HTTP retry attempts, including interrupted/failed attempts.
- `retry_promoted`: existing placeholders promoted by this invocation (including
  a placeholder created by a concurrent invocation).
- `retry_still_empty`: existing placeholders receiving a complete empty observation.
- `successful_existing_skipped`: terminal candidates excluded initially, plus
  successful rows encountered by the transactional recheck.

Injuries retain their existing terminal semantics, including unavailable rows.
Prediction snapshots and Telegram reports are unchanged.

## Verification and next step

Deterministic regression coverage includes first/repeated empty attempts, same-ID
promotion, full-row terminal immutability, injuries, window exclusion, quota stops,
all-page retries, identity conflicts, strict capture cutoff and simulated competing
saves. SQLite tests exercise recheck behavior; they do not prove real PostgreSQL
lock scheduling. Production PostgreSQL was not accessed.

Next: BV-002A2 — deploy/reconcile the fix and measure live odds availability.
Do not start BV-002B value calculations until corrected prospective data has
accumulated and been verified.
