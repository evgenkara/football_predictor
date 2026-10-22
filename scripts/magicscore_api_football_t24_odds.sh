#!/usr/bin/env bash
# Capture REAL API-Football T24 markets consumed by Official Picks and PRO bot.
# Uses the existing paid-plan 'odds' (600/day) share of the shared ledger.
# No new entitlement, no quota reset and no opportunistic LIVE borrowing.
set -Eeuo pipefail
umask 077
PROJECT=/data/projects/football_predictor
source "$PROJECT/scripts/api_football_quota_policy.sh"
export API_FOOTBALL_QUOTA_CONSUMER=odds

test -x "$PROJECT/.venv/bin/python"
test -f "$PROJECT/manage.py"
test -d "$PROJECT/logs"
cd "$PROJECT"

# Shared with existing odds collectors, so HTTP and quota checks serialize.
exec 9>"$PROJECT/logs/api_football_collection.lock"
if ! flock -w 25 9; then
    echo "T24 ODDS: DEFERRED collector lock busy"
    exit 0
fi

echo "T24 ODDS: START $(date --iso-8601=seconds) consumer=odds cap=$ODDS_DAILY_MAX"
"$PROJECT/.venv/bin/python" -B manage.py collect_api_football_odds \
    --hours-min 22 \
    --hours-max 30 \
    --max-requests 12 \
    --request-interval 0.35 \
    --skip-research-archive \
    --daily-reserve "$SAFETY_RESERVE"
# Do NOT supply --run-log: the legacy command loads the entire accumulated
# JSONL journal into RAM twice (on startup, then while computing diagnostics).
# This dedicated timer uses systemd's append-only journal for ODDS_RUN_JSON
# instead. The existing JSONL archive is not changed or truncated.
echo "T24 ODDS: FINISHED"
