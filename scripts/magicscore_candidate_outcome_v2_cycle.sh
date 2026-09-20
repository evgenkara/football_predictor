#!/usr/bin/env bash
set -euo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="${PROJECT}/.venv/bin/python"
LOCK="/tmp/magicscore-candidate-outcome-v2.lock"

exec 9>"${LOCK}"

if ! flock -n 9; then
    echo "Candidate Outcome v2 cycle already running; skip."
    exit 0
fi

cd "${PROJECT}"

echo
echo "======================================================================"
echo "MAGICSCORE CANDIDATE OUTCOME V2"
date --iso-8601=seconds
echo "======================================================================"

echo
echo "===== COLLECT ====="

"${PYTHON}" manage.py \
    collect_magicscore_candidate_outcomes_v2

echo
echo "===== M7R SHADOW SCORE ====="

"${PYTHON}" manage.py \
    collect_magicscore_m7r_shadow

echo
echo "===== M10R SHADOW SCORE ====="

"${PYTHON}" manage.py \
    collect_magicscore_m10r_shadow

echo
echo "===== M12 DAILY SHADOW SNAPSHOT ====="

"${PYTHON}" manage.py \
    collect_magicscore_m12_shadow

echo
echo "===== M13U BTTS SHADOW SCORE ====="

"${PYTHON}" manage.py \
    collect_magicscore_btts_m13_shadow

echo
echo "===== M15 DOUBLE CHANCE SHADOW SCORE ====="

"${PYTHON}" manage.py \
    collect_magicscore_m15_shadow

echo
echo "===== CROSS-MARKET DAILY PORTFOLIO SNAPSHOT ====="

"${PYTHON}" manage.py \
    collect_magicscore_cross_market_portfolio

echo
echo "===== CROSS-MARKET DAILY PORTFOLIO v2 SNAPSHOT ====="

"${PYTHON}" manage.py \
    collect_magicscore_cross_market_portfolio_v2

echo
echo "===== SETTLE ====="

"${PYTHON}" manage.py \
    settle_magicscore_candidate_outcomes_v2

echo
echo "===== M13U BTTS SHADOW SETTLE ====="

"${PYTHON}" manage.py \
    settle_magicscore_btts_m13_shadow

echo
echo "===== M15 DOUBLE CHANCE SHADOW SETTLE ====="

"${PYTHON}" manage.py \
    settle_magicscore_m15_shadow

echo
echo "===== M7R SHADOW REPORT ====="

"${PYTHON}" manage.py \
    report_magicscore_m7r_shadow

echo
echo "===== M10R SHADOW REPORT ====="

"${PYTHON}" manage.py \
    report_magicscore_m10r_shadow

echo
echo "===== M12 DAILY SHADOW REPORT ====="

"${PYTHON}" manage.py \
    report_magicscore_m12_shadow

echo
echo "===== M13U BTTS SHADOW REPORT ====="

"${PYTHON}" manage.py \
    report_magicscore_btts_m13_shadow

echo
echo "===== M15 DOUBLE CHANCE SHADOW REPORT ====="

"${PYTHON}" manage.py \
    report_magicscore_m15_shadow

echo
echo "===== CROSS-MARKET DAILY PORTFOLIO REPORT ====="

"${PYTHON}" manage.py \
    report_magicscore_cross_market_portfolio

echo
echo "===== CROSS-MARKET DAILY PORTFOLIO v2 REPORT ====="

"${PYTHON}" manage.py \
    report_magicscore_cross_market_portfolio_v2

echo
echo "===== FROZEN HYPOTHESES ====="

"${PYTHON}" manage.py \
    report_magicscore_candidate_v2_hypotheses

echo
echo "===== COMPLETE ====="

date --iso-8601=seconds
