#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
PROJECT=/data/projects/football_predictor
PY="$PROJECT/.venv/bin/python"

if [[ "${MAGICSCORE_NONODDS_COLLECT_ENABLED:-0}" != "1" ]]; then
    echo "NON-ODDS SOURCES: disabled (requires explicit .env opt-in)"
    exit 0
fi
[[ -x "$PY" && -d "$PROJECT/logs" ]] || {
    echo "NON-ODDS SOURCES: missing venv or logs directory" >&2
    exit 1
}
[[ "$(git -C "$PROJECT" branch --show-current)" == main ]]
git -C "$PROJECT" merge-base --is-ancestor origin/main HEAD
# Ignore only the unrelated, in-progress odds collector source. Never
# reset or stash it. Keep all other tracked non-artifact changes fail-closed.
[[ -z "$(git -C "$PROJECT" status --porcelain --untracked-files=no -- . ':(exclude)artifacts/**' ':(exclude)data_collector/management/commands/collect_api_football_odds.py')" ]]
exec 9>"$PROJECT/logs/magicscore_nonodds_sources.lock"
if ! flock -n 9; then
    echo "NON-ODDS SOURCES: other cycle active; skip"
    exit 0
fi
cd "$PROJECT"
"$PY" -B manage.py sync_full_football_sources \
    --apply --collect-only --skip-free-odds
echo "NON-ODDS SOURCES: quota-gated cycle complete"
