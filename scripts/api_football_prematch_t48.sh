#!/usr/bin/env bash
# Intended for one hourly operator-owned timer after PR acceptance.
# T24 remains the only specialized odds owner. This timer selects only the
# existing predictions/injuries ledger consumers.
set -uo pipefail
PROJECT="${MAGICSCORE_PROJECT_ROOT:-/data/projects/football_predictor}"
cd "$PROJECT" || exit 1
source "$PROJECT/scripts/api_football_quota_policy.sh" || exit 1
mkdir -p "$PROJECT/logs"
exec 9>"$PROJECT/logs/api_football_collection.lock"
if ! flock -w 25 9; then
  echo "PREMATCH T48: DEFERRED collector lock busy"
  exit 0
fi
exec "$PROJECT/.venv/bin/python" manage.py collect_api_football_prematch_t48 \
  --kinds predictions injuries \
  --max-requests-per-kind 100 \
  --daily-reserve 1000
