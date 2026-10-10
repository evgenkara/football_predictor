#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
PY="${MAGICSCORE_PYTHON:-.venv/bin/python}"

# Environment is supplied by systemd EnvironmentFile. Never shell-source .env.
# --limit is GOAL's per-page size (maximum 100), not the daily request budget.
for DAY in \
  "$(date -u -d yesterday +%F)" \
  "$(date -u +%F)" \
  "$(date -u -d tomorrow +%F)"
do
  echo "GOAL fixtures: $DAY"
  "$PY" manage.py collect_goal_api \
    --date "$DAY" \
    --limit 100 \
    --max-pages 20 \
    --sleep 0.4
done

"$PY" manage.py collect_goal_api_details \
  --date "$(date -u -d yesterday +%F)" \
  --limit 30 \
  --adaptive \
  --sleep 0.4
