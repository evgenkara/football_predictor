#!/usr/bin/env bash

set -uo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="$PROJECT/.venv/bin/python"

LOG_DIR="$PROJECT/logs"
LOG="$LOG_DIR/api_football_unattended.log"

mkdir -p "$LOG_DIR"

exec >> "$LOG" 2>&1

cd "$PROJECT"

echo
echo "===================================================================================================="
echo "PIPELINE START: $(date --iso-8601=seconds)"
echo "===================================================================================================="

# ------------------------------------------------------------------
# DISK GUARD: require at least 30 GB free.
# ------------------------------------------------------------------

FREE_KB=$(
    df --output=avail "$PROJECT" \
    | tail -1 \
    | tr -d ' '
)

MIN_FREE_KB=$((50 * 1024 * 1024))

if (( FREE_KB < MIN_FREE_KB )); then

    echo "ERROR: less than 30 GB free."
    df -h "$PROJECT"

    "$PYTHON" manage.py \
        send_api_football_report \
        --status failure \
        --error "CRITICAL: less than 30 GB free on /data" \
        || true

    exit 10
fi

echo
df -h "$PROJECT"

STATUS=0
FAILED_STAGES=()

run_retry() {

    local name="$1"
    shift

    local attempt
    local code

    for attempt in 1 2 3
    do
        echo
        echo "--------------------------------------------------------------------------------"
        echo "$name | attempt $attempt"
        echo "--------------------------------------------------------------------------------"

        "$@"
        code=$?

        if (( code == 0 )); then
            return 0
        fi

        echo "$name failed: exit=$code"

        if (( attempt < 3 )); then
            sleep $((attempt * 300))
        fi
    done

    return "$code"
}


# ================================================================
# 1. RECENT DATA — priority
# ================================================================

run_retry \
    "RECENT SYNC" \
    "$PYTHON" \
    manage.py \
    sync_api_football_recent \
    --days-back 2 \
    --days-forward 2 \
    --max-requests 400 \
    --request-interval 0.25 \
|| {
    STATUS=1
    FAILED_STAGES+=(
        "RECENT SYNC"
    )
}

# ================================================================
# 2. PROSPECTIVE API-FOOTBALL PREDICTIONS
# ================================================================

run_retry \
    "API-FOOTBALL PREDICTIONS" \
    "$PYTHON" \
    manage.py \
    collect_api_football_predictions \
    --hours-min 6 \
    --hours-max 30 \
    --max-requests 1000 \
    --request-interval 0.25 \
    --daily-reserve 500 \
|| {
    STATUS=1
    FAILED_STAGES+=(
        "API-FOOTBALL PREDICTIONS"
    )
}

# ================================================================
# 2. HISTORICAL BACKFILL
# ================================================================

run_retry \
    "HISTORICAL BACKFILL" \
    "$PYTHON" \
    manage.py \
    collect_api_football_global \
    --max-requests 7000 \
    --request-interval 0.25 \
    --daily-reserve 100 \
|| {
    STATUS=1
    FAILED_STAGES+=(
        "HISTORICAL BACKFILL"
    )
}


# ================================================================
# 3. NORMALIZATION — NO API REQUESTS
# ================================================================

run_retry \
    "NORMALIZATION" \
    "$PYTHON" \
    manage.py \
    normalize_api_football_global \
    --limit 200000 \
|| {
    STATUS=1
    FAILED_STAGES+=(
        "NORMALIZATION"
    )
}


# ================================================================
# 4. HEALTH REPORT
# ================================================================

"$PYTHON" manage.py shell <<'PY'
from data_collector.models import ApiFootballHistoricalCursor

from football.models import (
    ExternalMatchId,
    RawMatchData,
    MatchStatistics,
)

print()
print("=" * 100)
print("DAILY HEALTH REPORT")
print("=" * 100)

c = ApiFootballHistoricalCursor.objects.get(
    key="api_football_global_history_v1"
)

print("Cursor date:        ", c.next_date)
print("Cursor phase:       ", c.phase)
print("Dates completed:    ", c.dates_completed)
print("Fixtures discovered:", c.fixtures_discovered)
print("Detailed saved:     ", c.detailed_fixtures_saved)
print("Last error:         ", c.last_error or "-")

print()

print(
    "API match links:",
    ExternalMatchId.objects.filter(
        provider="api_football"
    ).count()
)

for data_type in (
    "fixture",
    "event",
    "statistics",
    "lineups",
    "players",
):
    print(
        f"{data_type:15s}",
        RawMatchData.objects.filter(
            provider="api_football",
            data_type=data_type,
        ).count(),
    )

print(
    "Normalized:",
    MatchStatistics.objects.filter(
        provider="api_football"
    ).count()
)

print(
    "Normalization errors:",
    RawMatchData.objects.filter(
        provider="api_football",
        data_type="statistics",
        normalization_status="error",
    ).count()
)

print("=" * 100)
PY


echo
echo "PIPELINE FINISH: $(date --iso-8601=seconds)"
echo "STATUS: $STATUS"
echo "===================================================================================================="

echo
echo "Sending Telegram report..."

if (( STATUS == 0 )); then

    "$PYTHON" manage.py \
        send_api_football_report \
        --status success \
        || true

else

    FAILED_TEXT="$(
        IFS=', '
        echo "${FAILED_STAGES[*]}"
    )"

    "$PYTHON" manage.py \
        send_api_football_report \
        --status failure \
        --error "Failed stages: $FAILED_TEXT" \
        || true

fi
exit "$STATUS"
