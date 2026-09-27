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
echo "===== M14 O/U 2.5 SHADOW SCORE ====="

"${PYTHON}" manage.py \
    collect_magicscore_m14_25_shadow

echo
echo "===== M16D GOAL DISTRIBUTION SHADOW SCORE ====="

if ! "${PYTHON}" manage.py \
    collect_magicscore_m16d_shadow
then
    echo "WARNING: M16D prospective collect failed; continuing shared shadow cycle." >&2
fi

echo
echo "===== M16G 1X2 FRAGILITY SHADOW SCORE ====="

if ! "${PYTHON}" manage.py \
    collect_magicscore_m16g_shadow
then
    echo "WARNING: M16G prospective collect failed; continuing shared shadow cycle." >&2
fi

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
echo "===== M14 O/U 2.5 SHADOW SETTLE ====="

"${PYTHON}" manage.py \
    settle_magicscore_m14_25_shadow

echo
echo "===== M16D GOAL DISTRIBUTION SHADOW SETTLE ====="

if ! "${PYTHON}" manage.py \
    settle_magicscore_m16d_shadow
then
    echo "WARNING: M16D prospective settle failed; continuing shared shadow cycle." >&2
fi

echo
echo "===== M16G 1X2 FRAGILITY SHADOW SETTLE ====="

if ! "${PYTHON}" manage.py \
    settle_magicscore_m16g_shadow
then
    echo "WARNING: M16G prospective settle failed; continuing shared shadow cycle." >&2
fi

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
echo "===== M16D GOAL DISTRIBUTION SHADOW REPORT ====="

if ! "${PYTHON}" manage.py \
    report_magicscore_m16d_shadow
then
    echo "WARNING: M16D prospective report failed; continuing shared shadow cycle." >&2
fi

echo
echo "===== M16G 1X2 FRAGILITY SHADOW REPORT ====="

if ! "${PYTHON}" manage.py \
    report_magicscore_m16g_shadow
then
    echo "WARNING: M16G prospective report failed; continuing shared shadow cycle." >&2
fi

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
echo
echo "===== M16L TEMPORAL MOVEMENT SHADOW COLLECT ====="

if ! "${PYTHON}" manage.py \
    collect_magicscore_m16l_shadow
then
    echo "WARNING: M16L prospective collect failed; continuing shared shadow cycle." >&2
fi

echo
echo "===== M16L TEMPORAL MOVEMENT SHADOW SETTLE ====="

if ! "${PYTHON}" manage.py \
    settle_magicscore_m16l_shadow
then
    echo "WARNING: M16L prospective settle failed; continuing shared shadow cycle." >&2
fi

echo
echo "===== M16L TEMPORAL MOVEMENT SHADOW REPORT ====="

if ! "${PYTHON}" manage.py \
    report_magicscore_m16l_shadow
then
    echo "WARNING: M16L prospective report failed; continuing shared shadow cycle." >&2
fi

echo
echo "===== M17C BTTS MODEL-DECISIVENESS SHADOW COLLECT ====="

if ! "${PYTHON}" manage.py \
    collect_magicscore_m17c_shadow
then
    echo "WARNING: M17C prospective collect failed; continuing shared shadow cycle." >&2
fi


echo
echo "===== M17C BTTS MODEL-DECISIVENESS SHADOW SETTLE ====="

if ! "${PYTHON}" manage.py \
    settle_magicscore_m17c_shadow
then
    echo "WARNING: M17C prospective settle failed; continuing shared shadow cycle." >&2
fi


echo
echo "===== M17C BTTS MODEL-DECISIVENESS SHADOW REPORT ====="

if ! "${PYTHON}" manage.py \
    report_magicscore_m17c_shadow
then
    echo "WARNING: M17C prospective report failed; continuing shared shadow cycle." >&2
fi

echo
echo "===== M17D GOAL MARKET ROUTER SHADOW COLLECT ====="

if ! "${PYTHON}" manage.py \
    collect_magicscore_m17d_shadow
then
    echo "WARNING: M17D prospective collect failed; continuing shared shadow cycle." >&2
fi

echo
echo "===== M17D GOAL MARKET ROUTER SHADOW SETTLE ====="

if ! "${PYTHON}" manage.py \
    settle_magicscore_m17d_shadow
then
    echo "WARNING: M17D prospective settle failed; continuing shared shadow cycle." >&2
fi

echo
echo "===== M17D GOAL MARKET ROUTER SHADOW REPORT ====="

if ! "${PYTHON}" manage.py \
    report_magicscore_m17d_shadow
then
    echo "WARNING: M17D prospective report failed; continuing shared shadow cycle." >&2
fi

echo
echo "===== TELEGRAM SELECTOR OBSERVATION RECONCILE ====="

if ! "${PYTHON}" manage.py \
    collect_magicscore_telegram_selector_observation
then
    echo \
        "WARNING: Telegram selector observation reconcile failed; continuing shared shadow cycle." \
        >&2
fi

echo
echo "===== TELEGRAM SELECTOR OBSERVATION SETTLE ====="

if ! "${PYTHON}" manage.py \
    settle_magicscore_telegram_selector_observation
then
    echo \
        "WARNING: Telegram selector observation settlement failed; continuing shared shadow cycle." \
        >&2
fi

echo
echo "===== TELEGRAM SELECTOR OBSERVATION REPORT ====="

if ! "${PYTHON}" manage.py \
    report_magicscore_telegram_selector_observation
then
    echo \
        "WARNING: Telegram selector observation report failed; continuing shared shadow cycle." \
        >&2
fi

echo
echo "===== TELEGRAM SELECTOR ARENA v1 COLLECT ====="

if ! "${PYTHON}" manage.py \
    collect_magicscore_telegram_selector_arena_v1
then
    echo \
        "WARNING: Telegram Selector Arena v1 collect failed; continuing shared shadow cycle." \
        >&2
fi

echo
echo "===== TELEGRAM SELECTOR ARENA v1 SETTLE ====="

if ! "${PYTHON}" manage.py \
    settle_magicscore_telegram_selector_arena_v1
then
    echo \
        "WARNING: Telegram Selector Arena v1 settlement failed; continuing shared shadow cycle." \
        >&2
fi

echo
echo "===== TELEGRAM SELECTOR ARENA v1 REPORT ====="

if ! "${PYTHON}" manage.py \
    report_magicscore_telegram_selector_arena_v1
then
    echo \
        "WARNING: Telegram Selector Arena v1 report failed; continuing shared shadow cycle." \
        >&2
fi

echo
echo "===== PREDICTABILITY SHADOW ROUTER v0.1 COLLECT ====="

if ! "${PYTHON}" manage.py \
    collect_magicscore_predictability_shadow_router_v01
then
    echo \
        "WARNING: Predictability Shadow Router v0.1 collect failed; continuing shared shadow cycle." \
        >&2
fi

echo
echo "===== PREDICTABILITY SHADOW ROUTER v0.1 SETTLE ====="

if ! "${PYTHON}" manage.py \
    settle_magicscore_predictability_shadow_router_v01
then
    echo \
        "WARNING: Predictability Shadow Router v0.1 settlement failed; continuing shared shadow cycle." \
        >&2
fi

echo
echo "===== PREDICTABILITY SHADOW ROUTER v0.1 REPORT ====="

if ! "${PYTHON}" manage.py \
    report_magicscore_predictability_shadow_router_v01
then
    echo \
        "WARNING: Predictability Shadow Router v0.1 report failed; continuing shared shadow cycle." \
        >&2
fi
