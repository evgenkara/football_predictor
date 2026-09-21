#!/usr/bin/env bash
set -euo pipefail

PROJECT="$(
    cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." \
    && pwd
)"

source "$PROJECT/scripts/api_football_quota_policy.sh"

export API_FOOTBALL_QUOTA_CONSUMER=odds_m20

mkdir -p "$PROJECT/logs"
cd "$PROJECT"

exec >>"$PROJECT/logs/api_football_odds_m20.log" 2>&1

echo
echo "===================================================================================================="
echo "M20 ODDS START: $(date --iso-8601=seconds)"
echo "consumer=$API_FOOTBALL_QUOTA_CONSUMER"
echo "daily_cap=$M20_DAILY_MAX"
echo "===================================================================================================="

exec 9>"$PROJECT/logs/api_football_collection.lock"

if ! flock -w 25 9; then
    echo "M20 ODDS skipped: collector lock busy $(date --iso-8601=seconds)"
    exit 0
fi

"$PROJECT/.venv/bin/python" manage.py \
    collect_api_football_odds_m20 \
    --max-requests 50 \
    --request-interval 0.35 \
    --daily-reserve "$SAFETY_RESERVE"

echo "M20 ODDS FINISH: $(date --iso-8601=seconds)"
