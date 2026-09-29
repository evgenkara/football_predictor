#!/usr/bin/env bash
set -euo pipefail

PROJECT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
source "$PROJECT/scripts/api_football_quota_policy.sh"
export API_FOOTBALL_QUOTA_CONSUMER=odds_retry
export API_FOOTBALL_DAILY_RESERVE="${API_FOOTBALL_DAILY_RESERVE:-500}"

MODE="${MAGICSCORE_ODDS_TARGET_MODE:-dry-run}"
MAX_REQUESTS="${MAGICSCORE_ODDS_TARGET_MAX_REQUESTS:-20}"
TARGET_DATE="${MAGICSCORE_ODDS_TARGET_DATE:-$(TZ=Europe/Kyiv date +%F)}"

case "$MODE" in
    execute) MODE_FLAG=--execute ;;
    dry-run) MODE_FLAG=--dry-run ;;
    *) echo "Invalid MAGICSCORE_ODDS_TARGET_MODE: $MODE" >&2; exit 64 ;;
esac

mkdir -p "$PROJECT/logs"
cd "$PROJECT"
exec >> "$PROJECT/logs/api_football_odds_targeted.log" 2>&1
exec 9>"$PROJECT/logs/api_football_collection.lock"
if ! flock -n 9; then
    echo "TARGETED ODDS skipped: collector lock busy $(date --iso-8601=seconds)"
    exit 0
fi

echo "TARGETED ODDS start mode=$MODE max_requests=$MAX_REQUESTS date=$TARGET_DATE $(date --iso-8601=seconds)"
exec "$PROJECT/.venv/bin/python" manage.py capture_magicscore_odds_targets \
    "$MODE_FLAG" --date "$TARGET_DATE" --max-requests "$MAX_REQUESTS" \
    --provider api_football
