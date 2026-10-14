#!/usr/bin/env bash
# Export schema-v5 canonical product from tested GitHub worktree, not dirty main.
# Purpose: deliver newly registered PFL and API-Football club rosters to VPS.
# No provider HTTP; does not alter existing fast LIVE Delta or context timers.
set -Eeuo pipefail
umask 077
BASE=/data/projects/football_predictor
WT=/data/projects/football_predictor_delivery
PY="$BASE/.venv/bin/python"
KEY=/home/karabass/.ssh/magicscore_product_sync
HOST=173.212.235.213
REMOTE="/var/lib/magicscore-sync/inbox/product.json.gz"
LOCK=/tmp/magicscore-product-sync.lock

test -x "$PY"
test -r "$KEY"
test -f "$WT/.env"
test "$(git -C "$WT" rev-parse HEAD)" = \
     "$(git -C "$WT" rev-parse origin/main)"
test -z "$(git -C "$WT" status --porcelain --untracked-files=no)"

exec 9>"$LOCK"
if ! flock -w 90 9; then
    echo "FULL PRODUCT: busy, next scheduled cycle will retry"
    exit 1
fi

tmp="$(mktemp /tmp/magicscore-roster-product.XXXXXX.json.gz)"
trap 'rm -f "$tmp"' EXIT
cd "$WT"
"$PY" -B manage.py export_magicscore_product \
    --output "$tmp" --past-days 3 --future-days 14

"$PY" - "$tmp" <<'PY'
import gzip, json, sys
with gzip.open(sys.argv[1], "rt", encoding="utf-8") as f:
    p = json.load(f)
assert p.get("schema_version") == 5
assert p.get("kind") != "live_delta_v1"
sections = p["sections"]
matches = sections["football.Match"]["rows"]
squads = sections["web.TeamRoster"]["rows"]
logos = sections.get("web.TeamLogo", {}).get("rows", [])
if len(matches) < 20:
    raise SystemExit("FULL PRODUCT: suspiciously small match population")
print("FULL PRODUCT: matches=%s rosters=%s PFL_rosters=%s" % (
    len(matches), len(squads),
    sum(r["provider"] == "pfl_official" for r in squads),
))
print("FULL PRODUCT: verified PFL club logos=%s" % len(logos))
PY

rsync -az --chmod=F640 \
    -e "ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
    "$tmp" "magicsync@$HOST:$REMOTE"
ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
    "magicsync@$HOST" \
    'sudo /usr/bin/systemctl start magicscore-product-import.service'
echo "FULL PRODUCT V5: TRANSFERRED AND IMPORT STARTED"
