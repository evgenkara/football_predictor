#!/usr/bin/env bash

set -euo pipefail

PROJECT="/home/karabass/football_predictor"
PYTHON="$PROJECT/.venv/bin/python"

LOG_DIR="$PROJECT/logs"
LOG="$LOG_DIR/api_football_mass_backfill.log"

mkdir -p "$LOG_DIR"

cd "$PROJECT"

echo "" >> "$LOG"
echo "====================================================================================================" >> "$LOG"
echo "START: $(date --iso-8601=seconds)" >> "$LOG"
echo "====================================================================================================" >> "$LOG"

"$PYTHON" manage.py backfill_api_football \
    --budget 100 \
    --season 2024 \
    >> "$LOG" 2>&1

echo "FINISH: $(date --iso-8601=seconds)" >> "$LOG"
