#!/usr/bin/env bash

set -uo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="$PROJECT/.venv/bin/python"
source "$PROJECT/scripts/api_football_quota_policy.sh" || exit 1

LOG_DIR="$PROJECT/logs"
LOG="$LOG_DIR/api_football_unattended.log"

# Release-safe default: extending discovery beyond the previously validated
# +8-day horizon requires an explicit operator opt-in. Stage 2D backfills use
# the management command directly in supervised, date-bounded tranches.
RECENT_DAYS_FORWARD="${API_FOOTBALL_RECENT_DAYS_FORWARD:-8}"

if ! [[ "$RECENT_DAYS_FORWARD" =~ ^[0-9]+$ ]] \
    || (( RECENT_DAYS_FORWARD < 2 || RECENT_DAYS_FORWARD > 45 )); then
    echo "ERROR: API_FOOTBALL_RECENT_DAYS_FORWARD must be an integer from 2 to 45." >&2
    exit 2
fi

mkdir -p "$LOG_DIR"

exec >> "$LOG" 2>&1

cd "$PROJECT"

# Serialize quota consumers with the lightweight odds timer.
exec 9>"$LOG_DIR/api_football_collection.lock"
flock 9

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

export API_FOOTBALL_QUOTA_CONSUMER=recent
# The unattended default remains +8. A wider horizon is enabled only through
# the explicit environment setting after its operational gate is approved.
# Detailed payloads are still fetched only for finished fixtures.
run_retry \
    "RECENT SYNC" \
    "$PYTHON" \
    manage.py \
    sync_api_football_recent \
    --days-back 2 \
    --days-forward "$RECENT_DAYS_FORWARD" \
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

export API_FOOTBALL_QUOTA_CONSUMER=predictions
run_retry \
    "API-FOOTBALL PREDICTIONS" \
    "$PYTHON" \
    manage.py \
    collect_api_football_predictions \
    --hours-min 6 \
    --hours-max 30 \
    --max-requests 1000 \
    --request-interval 0.25 \
    --daily-reserve "$PROTECTED_RESERVE" \
|| {
    STATUS=1
    FAILED_STAGES+=(
        "API-FOOTBALL PREDICTIONS"
    )
}

# ================================================================
# 3. PROSPECTIVE API-FOOTBALL INJURIES
# ================================================================

export API_FOOTBALL_QUOTA_CONSUMER=injuries
run_retry \
    "API-FOOTBALL INJURIES" \
    "$PYTHON" \
    manage.py \
    collect_api_football_injuries \
    --hours-min 6 \
    --hours-max 30 \
    --max-requests 1200 \
    --request-interval 0.25 \
    --daily-reserve "$PROTECTED_RESERVE" \
|| {
    STATUS=1
    FAILED_STAGES+=(
        "API-FOOTBALL INJURIES"
    )
}

# ================================================================
# 4. PROSPECTIVE API-FOOTBALL PRE-MATCH ODDS
# ================================================================

export API_FOOTBALL_QUOTA_CONSUMER=odds
run_retry \
    "API-FOOTBALL PRE-MATCH ODDS" \
    "$PYTHON" \
    manage.py \
    collect_api_football_odds \
    --run-log "$LOG_DIR/api_football_odds_runs.jsonl" \
    --hours-min 6 \
    --hours-max 30 \
    --max-requests "$ODDS_DAILY_MAX" \
    --request-interval 0.25 \
    --daily-reserve "$SAFETY_RESERVE" \
|| {
    STATUS=1
    FAILED_STAGES+=(
        "API-FOOTBALL PRE-MATCH ODDS"
    )
}

# ================================================================
# 5. HISTORICAL ARCHIVE — completed-state check, zero HTTP
# ================================================================

export API_FOOTBALL_QUOTA_CONSUMER=historical
run_retry \
    "HISTORICAL ARCHIVE STATUS" \
    "$PYTHON" \
    manage.py \
    collect_api_football_global \
    --max-requests 1 \
|| {
    STATUS=1
    FAILED_STAGES+=(
        "HISTORICAL ARCHIVE STATUS"
    )
}


# ================================================================
# 6. NORMALIZATION — NO API REQUESTS
# ================================================================

flock -u 9
unset API_FOOTBALL_QUOTA_CONSUMER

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
# 7. READ-ONLY ARCHIVE AUDIT AND HEALTH REPORT
# ================================================================

run_retry \
    "ARCHIVE CLOSURE AUDIT" \
    "$PYTHON" manage.py audit_api_football_archive \
    --output "$LOG_DIR/api_football_archive_closure.json" \
|| {
    STATUS=1
    FAILED_STAGES+=("ARCHIVE CLOSURE AUDIT")
}

"$PYTHON" manage.py shell <<'PY'
from data_collector.models import ApiFootballHistoricalCursor

from football.models import (
    ExternalMatchId,
    RawMatchData,
    MatchStatistics,
)
from predictions.models import (
    ApiFootballInjurySnapshot,
    ApiFootballOddsSnapshot,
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
from data_collector.services.archive_audit import status_lines
for line in status_lines(c):
    print(line)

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

print()
print("Prospective context:")
print(
    "Injury snapshots:",
    ApiFootballInjurySnapshot.objects.count(),
)
print(
    "Injury available:",
    ApiFootballInjurySnapshot.objects.filter(
        available=True
    ).count(),
)
print(
    "Injury empty:",
    ApiFootballInjurySnapshot.objects.filter(
        available=False
    ).count(),
)
print(
    "Odds snapshots:",
    ApiFootballOddsSnapshot.objects.count(),
)
print(
    "Odds available:",
    ApiFootballOddsSnapshot.objects.filter(
        available=True
    ).count(),
)
print(
    "Odds empty:",
    ApiFootballOddsSnapshot.objects.filter(
        available=False
    ).count(),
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
