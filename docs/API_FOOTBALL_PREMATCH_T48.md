# API-Football prematch T−48

`collect_api_football_prematch_t48` is the single owner of scheduled
predictions, injuries and pre-match odds from T−48 to kickoff. It queries only
canonical API-Football fixtures inside the indexed 48-hour window and accepts
only `scheduled`, `not_started` and `upcoming` matches with one unambiguous
provider fixture ID.

## Freshness and retry contract

| Slot | Due window | Successful observation remains fresh until |
| --- | --- | --- |
| `T48` | `48h >= time-to-kickoff > 24h` | entry to `T24` |
| `T24` | `24h >= time-to-kickoff > 6h` | entry to `T6` |
| `T6` | `6h >= time-to-kickoff > 0h` | kickoff |

Every completed response, including an empty response, is an immutable row
with its exact `captured_at`, canonical match, provider fixture ID and the
kickoff used for selection. Operational state deduplicates timer wakes by
`match + kind + slot + kickoff`; a reschedule therefore creates a new state and
does not overwrite history for the old kickoff.

Empty response retry TTL is 6h for predictions, 3h for injuries and 2h for
odds. Provider/transport errors retry after 1h. Both stop after three endpoint
attempts in one slot. Provider-declared league/season non-coverage is terminal
for that slot. A quota hold stops the affected consumer without borrowing or
bypassing the shared ledger.

## Delivery and isolation

Full Product Sync transports bounded typed prediction/injury rows but excludes
their provider RAW. Public odds use the existing canonical odds ledger and its
public whitelist. API-Football predictions remain source observations: this
path never creates or updates `MagicscorePredictionSnapshot`, `OfficialPick` or
Telegram delivery records.

## Activation after acceptance

Do not run the old daily `--hours-min 6 --hours-max 30` prematch commands and
this command concurrently. After review, the operator should make one existing
local timer call `scripts/api_football_prematch_t48.sh` hourly (maximum delay
from crossing T−48 is then one hour), then disable only the three old daily
prematch invocations. Keep calendar, M20 and Match Center consumers unchanged.
No unit/timer is changed by this PR.

The script sources the existing quota policy and uses its existing
`predictions`, `injuries` and `odds` consumers. It neither changes caps nor
trusts a configured 75k tier without the existing daily entitlement proof.

Known P1.3 blocker: `data_collector/api_football/paid_quota_policy.py` and the
current shell policy still describe a 10,000/day paid LIVE allocation, while
the owner policy caps LIVE at 6,500/day with a 1,000 protected reserve. This PR
does not alter that separate LIVE policy.
