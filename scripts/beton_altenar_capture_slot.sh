#!/usr/bin/env bash
set -euo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="$PROJECT/.venv/bin/python"
SCOPE="${1:-}"

if [[ "$SCOPE" != "today" && "$SCOPE" != "tomorrow" ]]; then
    echo "usage: $0 {today|tomorrow}" >&2
    exit 2
fi

export TZ="Europe/Kyiv"
cd "$PROJECT"

# TODAY and TOMORROW both run at 08:00. Queue briefly on one global lock so
# they remain non-concurrent without silently losing either scheduled capture.
exec 9>/tmp/magicscore-beton-altenar-snapshot.lock
if ! flock -w 300 9; then
    echo "BETON global capture lock unavailable after 300s; stopping safely." >&2
    exit 1
fi

echo "BETON immutable capture scope=$SCOPE local_time=$(date --iso-8601=seconds)"
exec "$PYTHON" manage.py capture_beton_altenar_snapshot --live-http "--$SCOPE"
