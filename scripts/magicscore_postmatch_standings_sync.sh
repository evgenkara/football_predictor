#!/usr/bin/env bash
# Bounded post-FT refresh using the EXISTING standings collector and LIVE Delta.
# Match Center keeps priority in the shared paid quota ledger; no new daemon.
set -Eeuo pipefail

PROJECT=/data/projects/football_predictor
cd "$PROJECT"
source "$PROJECT/scripts/api_football_quota_policy.sh"
export API_FOOTBALL_QUOTA_CONSUMER=match_center

# The existing Match Center timer verifies the daily /status entitlement.
# If it has not been verified, DailyQuota refuses charged requests.
"$PROJECT/.venv/bin/python" -B manage.py sync_magicscore_standings \
  --past-days 1 --future-days 7 \
  --postmatch-hours 4 --postmatch-retry-minutes 15 \
  --max-tables 3 --max-requests 3 \
  --max-age-minutes 360 --daily-reserve 1000 \
  --request-interval 0.25 --commit

# Delta export includes newly fetched TournamentStandings even when Match
# itself has stopped changing. The existing shared product-sync lock prevents
# a competing write to the VPS importer inbox; retry on the next timer tick.
bash "$PROJECT/scripts/magicscore_live_delta_push.sh"
