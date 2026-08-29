#!/usr/bin/env bash

set -euo pipefail

PROJECT="/home/karabass/football_predictor"
PYTHON="$PROJECT/.venv/bin/python"
LOG="$PROJECT/logs/api_football_backfill.log"

cd "$PROJECT"

echo "" >> "$LOG"
echo "================================================================================" >> "$LOG"
echo "START: $(date --iso-8601=seconds)" >> "$LOG"
echo "================================================================================" >> "$LOG"

echo "[1/2] Collecting API-Football statistics..." >> "$LOG"

"$PYTHON" manage.py collect_api_football_stats \
    --limit 100 \
    --season 140:2024 \
    >> "$LOG" 2>&1

echo "[2/2] Normalizing statistics..." >> "$LOG"

"$PYTHON" manage.py normalize_api_football_stats \
    --season 140:2024 \
    >> "$LOG" 2>&1

echo "FINISH: $(date --iso-8601=seconds)" >> "$LOG"
