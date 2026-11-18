#!/usr/bin/env bash
# Failure-isolated free-odds collector from the canonical local main checkout.
set -Eeuo pipefail
umask 077

BASE=/data/projects/football_predictor
WT=/data/projects/football_predictor
PY="$BASE/.venv/bin/python"

if [[ "${MAGICSCORE_FREE_ODDS_COLLECT_ENABLED:-0}" != "1" ]]; then
    echo "FREE ODDS: disabled"
    exit 0
fi

# App/SEO commits on remote main must not disable independent odds
# collection. Refuse behind-main only when the odds delivery dependencies
# themselves have changed, or when histories diverge.
source "$BASE/scripts/magicscore_delivery_mainline_guard.sh"
FREE_ODDS_CRITICAL_PATHS=(
    manage.py config football provider_data
    scripts/magicscore_free_odds_from_delivery.sh
    scripts/magicscore_delivery_mainline_guard.sh
)
magicscore_require_mainline_for_paths "$WT" "FREE ODDS" "${FREE_ODDS_CRITICAL_PATHS[@]}"
# The API-Football odds collector is being edited independently of these
# PropLine / The Odds API entrypoints. Keep every other tracked-code guard;
# do not let that one unrelated work-in-progress silently block Free Odds.
if ! dirty="$(git -C "$WT" status --porcelain --untracked-files=no -- . \
    ':(exclude)artifacts/**' \
    ':(exclude)data_collector/management/commands/collect_api_football_odds.py')"; then
    echo "FREE ODDS: failed to inspect tracked code changes" >&2
    exit 1
fi
if [[ -n "$dirty" ]]; then
    printf 'FREE ODDS: protected tracked changes block collection:\n%s\n' "$dirty" >&2
    exit 1
fi

exec 9>"$BASE/logs/magicscore_free_odds.lock"
if ! flock -n 9; then
    echo "FREE ODDS: collector already running"
    exit 0
fi
cd "$WT"

# Independent sources: a failure in The Odds API must not suppress PropLine.
# Per-provider management commands retain their own opt-in/quota guards.
failed=0
run_source() {
    local label="$1"
    shift
    echo "FREE ODDS: START source=$label"
    if "$PY" -B manage.py "$@"; then
        echo "FREE ODDS: OK source=$label"
    else
        local code=$?
        echo "FREE ODDS: FAILED source=$label exit=$code" >&2
        failed=1
    fi
}
run_source the_odds_api collect_soccer_odds_feeds --apply --source the_odds_api
run_source propline collect_soccer_odds_feeds --apply --source propline
run_source propline_extended collect_propline_extended --apply

if ((failed)); then
    echo "FREE ODDS: partial failure; inspect per-source logs" >&2
    exit 1
fi
echo "FREE ODDS: cycle completed"
