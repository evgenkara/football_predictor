# API-Football prematch T−48

`collect_api_football_prematch_t48` owns scheduled predictions and injuries
from T−48 to kickoff. The command can select validated endpoint kinds with
`--kinds`; the only scheduled invocation is explicitly
`--kinds predictions injuries`. The existing T24 service remains the single
specialized API-Football odds owner. The collector queries only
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

Empty response retry TTL is 6h for predictions and 3h for injuries. The
optional unscheduled odds implementation retains its 2h TTL for compatibility.
Provider/transport errors retry after 1h. Both stop after three endpoint
attempts in one slot. Provider-declared league/season non-coverage is terminal
for that slot. A quota hold stops the affected consumer without borrowing or
bypassing the shared ledger.

## Delivery and isolation

Default Full Product Sync remains schema v5 and does not include the new
sections. Only explicit `MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED=1` produces
schema v7 and transports bounded typed prediction/injury rows while excluding
their provider RAW. Public odds use the existing canonical odds ledger and its
public whitelist. API-Football predictions remain source observations: this
path never creates or updates `MagicscorePredictionSnapshot`, `OfficialPick` or
Telegram delivery records. The flag accepts only `0` or `1`; invalid values
stop export.

Provider archive delivery remains an independent schema-v6 invocation with
its three cursor lanes. Every batch now requires the exact current-import
`PRODUCT_SYNC_ACK schema=6 kind=provider_archive_delta_v1 result=success`
before its cursor is committed. Enabling provider v6 and prematch v7 in the
same full-sync invocation fails closed; use the existing independent provider
timer and ordinary Product Sync respectively.

## Runtime ownership after cutover

| Unit | Decision | Reason |
| --- | --- | --- |
| `magicscore-t24-odds.timer` | KEEP unchanged | Only specialized odds owner; schedule and logic are out of scope. |
| `magicscore-prematch-t48.timer` | ENABLE one hourly schedule | Predictions + injuries only, shared collection lock and ledger. |
| `football-api-unattended.timer` | KEEP; skip three legacy prematch blocks | Preserves 14-day calendar, recent normalization and reporting; daily odds must not duplicate T24. |
| `magicscore-product-sync.timer` | KEEP; opt in to v7 | Ordinary site delivery for typed predictions/injuries. |
| `magicscore-full-product-sync.timer` | KEEP | Unique full matches/rosters/PFL delivery. |
| `magicscore-provider-product-sync.timer` | KEEP | Unique source-native players/careers/archive schema v6 and independent ACK cursors. |
| Match Center/LIVE, BSD, PFL and player collector timers | KEEP unchanged | Unique protected data; this PR does not change their schedules or HTTP logic. |

## Activation after acceptance

Do not run the old daily `--hours-min 6 --hours-max 30` writers and the new
command concurrently. No unit/timer is changed or activated by this PR. Apply
the accepted commit in this order. The procedure assumes the already verified
schema-v7 importer and migration 0026 from PR #219; it performs no VPS or DB
change.

1. Before changing files, run the following read-only preflight and stop on any
   unexpected path, dirty tracked code outside `artifacts/**`, failed provider
   cursor, or non-success T24 result:

   ```bash
   cd /data/projects/football_predictor
   git branch --show-current
   git rev-parse HEAD
   git status --short --untracked-files=no -- . ':(exclude)artifacts/**'
   systemctl cat magicscore-t24-odds.timer magicscore-t24-odds.service football-api-unattended.service magicscore-product-sync.service magicscore-full-product-sync.service magicscore-provider-product-sync.service
   systemctl show -p ActiveState -p SubState -p Result -p ExecStart -p DropInPaths magicscore-t24-odds.timer magicscore-t24-odds.service football-api-unattended.timer magicscore-product-sync.timer magicscore-full-product-sync.timer magicscore-provider-product-sync.timer
   ```

2. With the accepted SHA checked out on local `main`, install only the tracked
   local unit/drop-ins, then atomically activate the single schedule. This does
   not alter VPS, DB data or existing provider/T24/LIVE units:

   ```bash
   cd /data/projects/football_predictor
   sudo install -m 0644 deploy/systemd/magicscore-prematch-t48.service /etc/systemd/system/magicscore-prematch-t48.service
   sudo install -m 0644 deploy/systemd/magicscore-prematch-t48.timer /etc/systemd/system/magicscore-prematch-t48.timer
   sudo install -d -m 0755 /etc/systemd/system/football-api-unattended.service.d /etc/systemd/system/magicscore-product-sync.service.d
   sudo install -m 0644 deploy/systemd/football-api-unattended.service.d/collectors-final.conf /etc/systemd/system/football-api-unattended.service.d/collectors-final.conf
   sudo install -m 0644 deploy/systemd/magicscore-product-sync.service.d/prematch-v7.conf /etc/systemd/system/magicscore-product-sync.service.d/prematch-v7.conf
   sudo systemctl daemon-reload
   sudo systemctl enable --now magicscore-prematch-t48.timer
   ```

   Do not start `football-api-unattended.service` manually. Its next daily run
   keeps recent/calendar/normalize/report stages and skips legacy predictions,
   injuries and odds. Do not add the v7 flag to provider delivery.
3. Before considering activation healthy, verify one offline/no-due cycle,
   then the first quota-authorized scheduled cycle: one JSON summary, expected
   consumers, no duplicate fresh calls, and a subsequent schema-v7 Product
   Sync current-invocation
   `PREMATCH_T48_ACK schema=7 predictions=N injuries=N result=success` plus
   `PRODUCT_SYNC_ACK schema=7 ... result=success`. Generic ACK alone is
   insufficient. Do not bypass a quota hold for this check.

Rollback (exact local targets only; migration 0026 and collected data stay):

```bash
sudo systemctl disable --now magicscore-prematch-t48.timer
sudo rm -f /etc/systemd/system/football-api-unattended.service.d/collectors-final.conf
sudo rm -f /etc/systemd/system/magicscore-product-sync.service.d/prematch-v7.conf
sudo rm -f /etc/systemd/system/magicscore-prematch-t48.service /etc/systemd/system/magicscore-prematch-t48.timer
sudo systemctl daemon-reload
sudo systemctl reset-failed magicscore-prematch-t48.service
```

This restores legacy daily writers and schema-v5 ordinary sends on their next
scheduled invocations; T24/provider/LIVE/full sync remain untouched. If a v7
import fails, disable the new timer first and remove only the v7 drop-in; never
fall back inside the same failed send and never move a provider cursor manually.

## Compact daily control (existing state only)

```bash
systemctl --failed --no-pager
journalctl --since today -u magicscore-prematch-t48.service -u magicscore-t24-odds.service -u magicscore-product-sync.service -u magicscore-provider-product-sync.service --no-pager -o cat
jq '{day,remaining,used,confirmed_api_limit,quota_status_baselined_day,quota_header_hold}' logs/api_football_quota.json
jq . logs/api_football_recent_calendar_success.json
stat -c '%y %n' artifacts/provider_product_delivery/*.cursor
```

Stop and roll back on LIVE `used.match_center > 6500`, remaining quota at or
below 1000, a quota hold not reconciled for the current UTC day, T24 failure,
calendar freshness older than 14 days, missing current v7/v6 ACK, or a provider
cursor timestamp newer than its successful ACK.

The script sources the existing quota policy and uses only its existing
`predictions` and `injuries` consumers. The shared ledger enforces LIVE at
6,500/day and the common reserve at 1,000; a configured 75k tier remains
unusable until the existing authenticated `/status` baseline for that UTC day.
