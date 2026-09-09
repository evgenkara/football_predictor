#!/usr/bin/env bash
set -euo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="$PROJECT/.venv/bin/python"
LOG_DIR="$PROJECT/logs"
LOG="$LOG_DIR/api_football_odds_retry.log"
mkdir -p "$LOG_DIR"
exec >> "$LOG" 2>&1
trap 'status=$?; echo "ODDS RETRY FINISH: $(date --iso-8601=seconds)"; echo "STATUS: $status"; exit "$status"' EXIT
echo "ODDS RETRY START: $(date --iso-8601=seconds)"
cd "$PROJECT"
"$PYTHON" manage.py collect_api_football_odds \
    --hours-min 6 \
    --hours-max 30 \
    --max-requests 450 \
    --request-interval 0.25 \
    --daily-reserve 400
