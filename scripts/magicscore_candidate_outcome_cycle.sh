#!/usr/bin/env bash
set -euo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="${PROJECT}/.venv/bin/python"
LOCK="/tmp/magicscore-candidate-outcome-v1.lock"

exec 9>"${LOCK}"

if ! flock -n 9; then
    echo "Candidate Outcome v1 settlement already running; skip."
    exit 0
fi

cd "${PROJECT}"

echo
echo "======================================================================"
echo "MAGICSCORE CANDIDATE OUTCOME V1 — SETTLEMENT ONLY"
date --iso-8601=seconds
echo "======================================================================"

"${PYTHON}" manage.py \
    settle_magicscore_candidate_outcomes

echo
echo "===== COMPLETE ====="
date --iso-8601=seconds
