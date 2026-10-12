#!/usr/bin/env bash
set -euo pipefail

PROJECT="$(
    cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." \
    && pwd
)"

source \
    "$PROJECT/scripts/api_football_quota_policy.sh"

# Uses the SAME protected odds_retry quota ledger.
# We do not create an uncontrolled new API allocation.
export API_FOOTBALL_QUOTA_CONSUMER=odds_retry

mkdir -p "$PROJECT/logs"

cd "$PROJECT"

exec >> \
    "$PROJECT/logs/api_football_odds_late.log" \
    2>&1

exec 9>"$PROJECT/logs/api_football_collection.lock"

if ! flock -n 9; then
    echo \
        "ODDS LATE skipped: collector lock busy" \
        "$(date --iso-8601=seconds)"
    exit 0
fi

echo \
    "ODDS LATE start" \
    "$(date --iso-8601=seconds)"

exec \
    "$PROJECT/.venv/bin/python" \
    manage.py \
    collect_api_football_odds \
    --hours-min 0.5 \
    --hours-max 6 \
    --max-requests 25 \
    --request-interval 0.35 \
    --daily-reserve "$SAFETY_RESERVE" \
    --run-log \
    "$PROJECT/logs/api_football_odds_runs.jsonl" \
    "$@"
