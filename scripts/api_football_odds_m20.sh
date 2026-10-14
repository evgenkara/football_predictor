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

M17_V091_ARTIFACT_DIR="$PROJECT/artifacts/production/magicscore_1x2_v0.9.1_20260915T004255+0300"

echo "===== M17-v3 T24 V091 PRE-CAPTURE ====="
if ! "$PROJECT/.venv/bin/python" manage.py \
    record_magicscore_v091 \
    --artifact-dir "$M17_V091_ARTIFACT_DIR" \
    --min-hours-ahead 22 \
    --hours-ahead 26 \
    --snapshot-label M17_T24
then
    echo "WARNING: M17-v3 T24 V091 pre-capture failed; M20 collection continues." >&2
fi

"$PROJECT/.venv/bin/python" manage.py \
    collect_api_football_odds_m20 \
    --max-requests 25 \
    --request-interval 0.35 \
    --daily-reserve "$SAFETY_RESERVE"


echo "===== M17-v3 PREDICTABILITY COLLECT ====="
if ! "$PROJECT/.venv/bin/python" manage.py \
    collect_magicscore_m17_v3_shadow
then
    echo "WARNING: M17-v3 prospective collect failed; M20 capture remains valid." >&2
fi

# >>> MARKET_EDGE_M20_HOOK_V1 (read-only, no API) >>>
# Optional local-only research hook; never run automatically just because
# a stale artifact and an untracked research script happen to exist.
# Enable explicitly via MAGICSCORE_MARKET_EDGE_HOOK_ENABLED=1.
# Research failures must never cause the M20 collector unit to fail.
if [[ "${MAGICSCORE_MARKET_EDGE_HOOK_ENABLED:-0}" == "1" \
   && -f "$PROJECT/artifacts/model_arena/market_edge_lab_v1/freeze.json" ]]; then
    if [[ -f "$PROJECT/scripts/magicscore_market_edge_v1.py" ]]; then
        for market_edge_action in capture settle; do
            if ! OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONPATH="$PROJECT" \
                "$PROJECT/.venv/bin/python" -B \
                "$PROJECT/scripts/magicscore_market_edge_v1.py" "$market_edge_action"; then
                echo "WARNING: Market Edge $market_edge_action failed; M20 remains active" >&2
            fi
        done
    else
        echo "WARNING: Market Edge research script absent; skipping" >&2
    fi
fi
# <<< MARKET_EDGE_M20_HOOK_V1 <<<

echo "M20 ODDS FINISH: $(date --iso-8601=seconds)"
