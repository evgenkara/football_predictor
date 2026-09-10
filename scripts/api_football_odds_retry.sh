#!/usr/bin/env bash
set -euo pipefail
PROJECT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
source "$PROJECT/scripts/api_football_quota_policy.sh"
export API_FOOTBALL_QUOTA_CONSUMER=odds_retry
mkdir -p "$PROJECT/logs"
cd "$PROJECT"
exec >> "$PROJECT/logs/api_football_odds_retry.log" 2>&1
exec 9>"$PROJECT/logs/api_football_collection.lock"
if ! flock -n 9; then
    echo "ODDS RETRY skipped: collector lock busy $(date --iso-8601=seconds)"
    exit 0
fi
exec "$PROJECT/.venv/bin/python" manage.py collect_api_football_odds \
    --hours-min 6 --hours-max 30 --max-requests "$ODDS_CYCLE_MAX" \
    --request-interval 0.35 --daily-reserve "$SAFETY_RESERVE" \
    --run-log "$PROJECT/logs/api_football_odds_runs.jsonl" "$@"
