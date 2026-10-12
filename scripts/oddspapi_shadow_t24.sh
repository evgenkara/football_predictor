#!/usr/bin/env bash

set -Eeuo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="$PROJECT/.venv/bin/python"

export TZ="Europe/Kyiv"
export PYTHONUNBUFFERED=1

LOG_DIR="$PROJECT/logs/oddspapi_shadow"
mkdir -p "$LOG_DIR"

TARGET_DATE="$(date -d tomorrow +%F)"
LOG="$LOG_DIR/t24_${TARGET_DATE}.log"

exec >>"$LOG" 2>&1

cd "$PROJECT"

# Не допускаем двух одновременных shadow collectors.
exec 9>"$LOG_DIR/t24.lock"

if ! flock -n 9; then
    echo "Another OddsPapi shadow collector is already running."
    exit 0
fi

echo
echo "===================================================================================================="
echo "ODDSPAPI SHADOW T24 START"
echo "started_at=$(date --iso-8601=seconds)"
echo "target_date=$TARGET_DATE"
echo "bookmaker=1xbet"
echo "===================================================================================================="

# DB preflight
"$PYTHON" manage.py shell -c \
    "from django.db import connection; connection.ensure_connection(); print('database=OK')"

echo
echo "===== COLLECTION ====="

"$PYTHON" manage.py collect_oddspapi_fallback_shadow \
    --date "$TARGET_DATE" \
    --snapshot-label T24 \
    --bookmaker 1xbet

echo
echo "===== COVERAGE REPORT ====="

"$PYTHON" manage.py report_oddspapi_shadow_coverage \
    --date "$TARGET_DATE" \
    --snapshot-label T24 \
    --bookmaker 1xbet

echo
echo "===== CONSISTENCY DIAGNOSTIC ====="

"$PYTHON" manage.py report_oddspapi_shadow_missing_targets \
    --date "$TARGET_DATE" \
    --snapshot-label T24 \
    --bookmaker 1xbet

echo
echo "===================================================================================================="
echo "ODDSPAPI SHADOW T24 COMPLETE"
echo "finished_at=$(date --iso-8601=seconds)"
echo "target_date=$TARGET_DATE"
echo "===================================================================================================="
