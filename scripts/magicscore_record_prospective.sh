#!/usr/bin/env bash

set -euo pipefail

readonly PROJECT_ROOT="/data/projects/football_predictor"
readonly PYTHON="$PROJECT_ROOT/.venv/bin/python"
readonly ARTIFACT_DIR="$PROJECT_ROOT/artifacts/production/magicscore_1x2_v0.9.1_20260915T004255+0300"
readonly LOCK_FILE="/tmp/football_predictor_magicscore_record_prospective.lock"
export PYTHONUNBUFFERED=1

finish() {
    local status=$?
    trap - EXIT
    echo "MAGICSCORE_RECORD_PROSPECTIVE end=$(date --iso-8601=seconds) status=$status"
    exit "$status"
}
trap finish EXIT

echo "MAGICSCORE_RECORD_PROSPECTIVE start=$(date --iso-8601=seconds)"

exec 9>"$LOCK_FILE"
if ! flock --nonblock 9; then
    echo "MAGICSCORE_RECORD_PROSPECTIVE skip=already_running"
    exit 0
fi

cd -- "$PROJECT_ROOT"

"$PYTHON" manage.py record_magicscore_v091 \
    --artifact-dir "$ARTIFACT_DIR" \
    --hours-ahead 24

echo "MAGICSCORE_OFFICIAL_PICK_SELECTION start=$(date --iso-8601=seconds)"
"$PYTHON" manage.py select_magicscore_official_picks --commit
echo "MAGICSCORE_OFFICIAL_PICK_SELECTION end=$(date --iso-8601=seconds)"
