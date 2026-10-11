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

"$PYTHON" manage.py sync_api_football_recent \
    --days-back 1 \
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
