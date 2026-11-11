#!/usr/bin/env bash

set -euo pipefail

readonly PROJECT_ROOT="/data/projects/football_predictor"
readonly PYTHON="$PROJECT_ROOT/.venv/bin/python"
readonly LOCK_FILE="/tmp/football_predictor_magicscore_results_refresh.lock"

finish() {
    local status=$?
    trap - EXIT
    echo "MAGICSCORE_RESULTS_REFRESH end=$(date --iso-8601=seconds) status=$status"
    exit "$status"
}
trap finish EXIT

echo "MAGICSCORE_RESULTS_REFRESH start=$(date --iso-8601=seconds)"

exec 9>"$LOCK_FILE"
if ! flock --nonblock 9; then
    echo "MAGICSCORE_RESULTS_REFRESH skip=already_running"
    exit 0
fi

cd -- "$PROJECT_ROOT"
export API_FOOTBALL_QUOTA_CONSUMER=recent

# Some provider competitions publish final results up to 48 hours after
# kickoff. Ordinary cycles keep today's/yesterday's short window; eight
# bounded catch-up cycles a day also revisit the second previous UTC day.
# Systemd's timer accuracy can delay a scheduled :00 tick slightly.
UTC_SLOT="$(date -u +%H:%M)"
RESULT_DAYS_BACK=1
if [[ "$UTC_SLOT" =~ ^(00|03|06|09|12|15|18|21):0[0-3]$ ]]; then
    RESULT_DAYS_BACK=2
fi
echo "MAGICSCORE_RESULTS_WINDOW utc=$UTC_SLOT days_back=$RESULT_DAYS_BACK"

"$PYTHON" manage.py sync_api_football_recent \
    --days-back "$RESULT_DAYS_BACK" \
    --days-forward 0 \
    --max-requests 100 \
    --request-interval 0.25


"$PYTHON" manage.py settle_magicscore_v091

echo "===== M17-v3 PREDICTABILITY SETTLE ====="
if ! "$PYTHON" manage.py \
    settle_magicscore_m17_v3_shadow
then
    echo "WARNING: M17-v3 settlement failed; results refresh remains valid." >&2
fi

echo "===== M17-v3 PREDICTABILITY REPORT ====="
if ! "$PYTHON" manage.py \
    report_magicscore_m17_v3_shadow
then
    echo "WARNING: M17-v3 report failed; results refresh remains valid." >&2
fi
