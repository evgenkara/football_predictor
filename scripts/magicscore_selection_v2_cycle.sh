#!/usr/bin/env bash
set -euo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="${PROJECT}/.venv/bin/python"
LOCK="/tmp/magicscore-selection-v2.lock"

exec 9>"${LOCK}"

if ! flock -n 9; then
    echo "Selection V2 cycle already running; skip."
    exit 0
fi

cd "${PROJECT}"

echo
echo "======================================================================"
echo "MAGICSCORE SELECTION V2 CYCLE"
date --iso-8601=seconds
echo "======================================================================"

echo
echo "===== COLLECT ====="
"${PYTHON}" manage.py collect_magicscore_selection_v2_shadow

echo
echo "===== SETTLE ====="
"${PYTHON}" manage.py settle_magicscore_selection_v2_shadow

echo
echo "===== COMPLETE ====="
date --iso-8601=seconds
