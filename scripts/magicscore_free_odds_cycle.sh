#!/usr/bin/env bash
# Network access is opt-in, never by installing or enabling the timer alone.
set -Eeuo pipefail
umask 077
PROJECT=/data/projects/football_predictor
PY="$PROJECT/.venv/bin/python"

if [[ "${MAGICSCORE_FREE_ODDS_COLLECT_ENABLED:-0}" != "1" ]]; then
    echo "FREE ODDS: disabled (set MAGICSCORE_FREE_ODDS_COLLECT_ENABLED=1)"
    exit 0
fi

[[ -x "$PY" && -f "$PROJECT/manage.py" ]] || {
    echo "FREE ODDS: missing Python or local repository" >&2
    exit 1
}
[[ -d "$PROJECT/logs" ]] || {
    echo "FREE ODDS: logs directory absent" >&2
    exit 1
}

# One active odds cycle across systemd and human-invoked runs.
exec 9>"$PROJECT/logs/magicscore_free_odds.lock"
if ! flock -n 9; then
    echo "FREE ODDS: another cycle is running; skip"
    exit 0
fi

cd "$PROJECT"
# Both providers are admitted through their own DB quota ledgers:
# PropLine: 900 rolling/day; The Odds API: 380 conservative credits/30d.
# Missing keys and explicit provider kill switches continue to block HTTP.
"$PY" -B manage.py collect_soccer_odds_feeds --apply --source the_odds_api
"$PY" -B manage.py collect_soccer_odds_feeds --apply --source propline
"$PY" -B manage.py collect_propline_extended --apply
echo "FREE ODDS: bounded cycle finished; no model/product promotion"
