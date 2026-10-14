#!/usr/bin/env bash
# One read-only run: actual VPS Team Center state vs LOCAL stored provider RAW.
# No PFL/API HTTP, no database writes, no service restarts, no deployment.
set -Eeuo pipefail
umask 077
BASE=/data/projects/football_predictor
WT=/data/projects/football_predictor_delivery
PY="$BASE/.venv/bin/python"
HOST=173.212.235.213
OUT="$HOME/magicscore-roster-inventory"
test -x "$PY"
test -f "$WT/scripts/export_web_roster_state.py"
test -z "$(git -C "$WT" status --porcelain --untracked-files=no)"
test "$(git -C "$WT" rev-parse HEAD)" = \
     "$(git -C "$WT" rev-parse origin/main)" || {
    echo "STOP: delivery worktree isn't current GitHub main" >&2
    exit 1
}

site="$(mktemp /tmp/magicscore-site-rosters.XXXXXX.json)"
trap 'rm -f "$site"' EXIT

echo "===== SITE: ACTUAL VISIBLE REGISTRATIONS (READ ONLY) ====="
ssh -o BatchMode=yes root@"$HOST" \
  'cd /opt/magicscore/app &&
   /opt/magicscore/bin/env_exec.py /opt/magicscore/.venv/bin/python -B manage.py shell' \
  < "$WT/scripts/export_web_roster_state.py" |
  sed -n 's/^MAGICSCORE_SITE_ROSTER_JSON=//p' > "$site"
test -s "$site" || { echo "STOP: empty VPS site roster state" >&2; exit 1; }

echo "===== LOCAL: RAW VS SITE (READ ONLY) ====="
cd "$WT"
"$PY" -B manage.py inventory_missing_club_rosters \
  --site-state "$site" --output-dir "$OUT"

echo "===== ONE-PASS SUMMARY ====="
cat "$OUT/summary.json"
echo
echo "===== OUTPUT CSV ====="
ls -lh "$OUT"/*.csv
echo "Inventory complete: $OUT"
