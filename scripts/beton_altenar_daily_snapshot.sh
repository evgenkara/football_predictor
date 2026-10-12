#!/usr/bin/env bash
set -euo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="$PROJECT/.venv/bin/python"
HISTORY_ROOT="$PROJECT/cache/beton_altenar/history"

export TZ="Europe/Kyiv"

cd "$PROJECT"

exec 9>/tmp/magicscore-beton-altenar-snapshot.lock
if ! flock -n 9; then
    echo "BETON snapshot runner already active; exiting."
    exit 0
fi

TODAY="$(date +%F)"
TARGET_DATE="$(date -d tomorrow +%F)"

echo "======================================================================"
echo "BETON/ALTENAR NEXT-DAY SNAPSHOT RUNNER"
echo "======================================================================"
echo "local time:   $(date --iso-8601=seconds)"
echo "today:        $TODAY"
echo "target date:  $TARGET_DATE"
echo "scope:        tomorrow"
echo "protocol:     longitudinal v0.6"
echo

# One canonical TOMORROW snapshot per target date.
if "$PYTHON" - "$TARGET_DATE" "$HISTORY_ROOT" <<'PY'
import json
import sys
from pathlib import Path

target_date = sys.argv[1]
root = Path(sys.argv[2])

if root.exists():
    for path in sorted(root.rglob("*.meta.json")):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue

        if (
            meta.get("local_date") == target_date
            and meta.get("scope") == "tomorrow"
            and meta.get("culture") == "en-GB"
        ):
            print(f"Existing canonical snapshot: {path}")
            raise SystemExit(0)

raise SystemExit(1)
PY
then
    echo "Canonical snapshot for $TARGET_DATE already exists."
    echo "HTTP requests performed: 0"
    exit 0
fi

echo "No canonical snapshot exists for $TARGET_DATE."
echo "Starting exactly one BETON request..."
echo

"$PYTHON" manage.py capture_beton_altenar_snapshot \
    --live-http \
    --tomorrow

echo
echo "======================================================================"
echo "OFFLINE POST-CAPTURE AUDITS"
echo "======================================================================"

"$PYTHON" manage.py audit_beton_longitudinal
"$PYTHON" manage.py audit_beton_longitudinal_entities --examples 10
"$PYTHON" manage.py audit_beton_longitudinal_coverage

echo
echo "BETON next-day run completed successfully."
echo "finished: $(date --iso-8601=seconds)"
