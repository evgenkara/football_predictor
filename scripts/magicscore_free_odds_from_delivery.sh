#!/usr/bin/env bash
# Runtime counterpart of /etc/magicscore/free-odds-from-delivery.sh.
# The provider delivery worktree is deliberately pinned independently of
# moving origin/main, just as the production product-sync wrapper already is.
set -Eeuo pipefail
umask 077

BASE=/data/projects/football_predictor
WT=/data/projects/football_predictor_delivery
PY="$BASE/.venv/bin/python"

if [[ "${MAGICSCORE_FREE_ODDS_COLLECT_ENABLED:-0}" != "1" ]]; then
    echo "FREE ODDS: disabled"
    exit 0
fi

# The installer substitutes this placeholder with the exact clean delivery
# worktree commit. The installed file therefore needs no env configuration,
# cannot accidentally follow moving origin/main, and fails closed if copied
# directly from source without pin injection.
PIN="__MAGICSCORE_FREE_ODDS_DELIVERY_COMMIT__"
if [[ ! "$PIN" =~ ^[0-9a-f]{40}$ ]]; then
    echo "FREE ODDS: immutable delivery commit not installed" >&2
    exit 1
fi
ACTUAL_HEAD="$(git -C "$WT" rev-parse HEAD)" || {
    echo "FREE ODDS: delivery worktree inaccessible" >&2
    exit 1
}
if [[ "$ACTUAL_HEAD" != "$PIN" ]]; then
    echo "FREE ODDS: delivery checkout differs from immutable pin" >&2
    exit 1
fi
DIRTY="$(git -C "$WT" status --porcelain --untracked-files=no)" || {
    echo "FREE ODDS: cannot verify worktree cleanliness" >&2
    exit 1
}
if [[ -n "$DIRTY" ]]; then
    echo "FREE ODDS: delivery checkout contains tracked modifications" >&2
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
