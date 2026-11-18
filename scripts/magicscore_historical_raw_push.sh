#!/usr/bin/env bash
# One bounded, offline historical Match Center RAW batch per scheduled run.
# Uses existing magicsync transport, shared Product Sync lock and exact ACK.
set -Eeuo pipefail
umask 077

BASE=/data/projects/football_predictor
PY="$BASE/.venv/bin/python"
KEY=/home/karabass/.ssh/magicscore_product_sync
HOST=173.212.235.213
REMOTE=/var/lib/magicscore-sync/inbox/product.json.gz
LANE="${1:-}"
[[ "$LANE" == recent || "$LANE" == archive ]] || { echo 'Usage: magicscore_historical_raw_push.sh recent|archive' >&2; exit 2; }
if [[ "${MAGICSCORE_HISTORY_RAW_ENABLED:-0}" != 1 ]]; then
  echo "HISTORY_RAW=DISABLED lane=$LANE"
  exit 0
fi
[[ -x "$PY" && -r "$KEY" && -f "$BASE/manage.py" ]] || { echo 'HISTORY_RAW=BLOCKED missing project, interpreter or SSH key' >&2; exit 1; }
source "$BASE/scripts/control_delivery_ack.sh"

# This is the SAME lock used by Full Product Sync, LIVE Delta and archive.
exec 9>/tmp/magicscore-product-sync.lock
if ! flock -n 9; then
  echo "HISTORY_RAW=BUSY lane=$LANE (retry at next scheduled interval)"
  exit 0
fi

# Never run a silently edited or divergent delivery implementation.
cd "$BASE"
[[ "$(git branch --show-current)" == main ]] || { echo 'HISTORY_RAW=BLOCKED runtime branch is not main' >&2; exit 1; }
paths=(predictions/services/historical_raw_delivery.py \
       predictions/management/commands/export_magicscore_historical_raw.py \
       predictions/services/product_sync.py scripts/magicscore_historical_raw_push.sh \
       scripts/magicscore_historical_raw_state.py scripts/control_delivery_ack.sh)
[[ -z "$(git status --porcelain --untracked-files=no -- "${paths[@]}")" ]] || { echo 'HISTORY_RAW=BLOCKED dirty delivery code' >&2; exit 1; }
if git merge-base --is-ancestor origin/main HEAD; then
  : # current (or ahead) of tracked remote
elif git merge-base --is-ancestor HEAD origin/main; then
  # An unrelated homepage/Android commit must not stop Match Center repair.
  changed="$(git diff --name-only HEAD origin/main -- "${paths[@]}")"
  [[ -z "$changed" ]] || { echo "HISTORY_RAW=BLOCKED delivery code changed on origin/main: $changed" >&2; exit 1; }
else
  echo 'HISTORY_RAW=BLOCKED divergent local main'
  exit 1
fi

STATE="$BASE/artifacts/provider_product_delivery/history_raw_${LANE}_v1.json"
STATE_PY="$BASE/scripts/magicscore_historical_raw_state.py"
CURSOR="$($PY -B "$STATE_PY" next --lane "$LANE" --state "$STATE")"
if [[ "$CURSOR" == WAIT ]]; then
  echo "HISTORY_RAW=WAIT lane=$LANE (completed sweep cooldown)"
  exit 0
fi
[[ "$CURSOR" =~ ^(0|[1-9][0-9]*)$ ]] || { echo 'HISTORY_RAW=BLOCKED bad cursor'; exit 1; }

WORK="$(mktemp -d /tmp/magicscore-history-raw.XXXXXXXX)"
trap 'rm -rf -- "$WORK"' EXIT
PACK="$WORK/history.json.gz"
META="$WORK/meta.json"
"$PY" -B manage.py export_magicscore_historical_raw \
  --lane "$LANE" --after-id "$CURSOR" --limit "${MAGICSCORE_HISTORY_RAW_BATCH:-12}" \
  --output "$PACK" --meta "$META"

RESULT="$($PY -B - "$META" <<'PY'
import json,sys
x=json.load(open(sys.argv[1]))
print('EOF' if x['eof'] else 'PACKET')
PY
)"
if [[ "$RESULT" == EOF ]]; then
  "$PY" -B "$STATE_PY" eof --lane "$LANE" --state "$STATE" --meta "$META"
  exit 0
fi
[[ "$RESULT" == PACKET && -s "$PACK" ]] || { echo 'HISTORY_RAW=BLOCKED no packet'; exit 1; }
SOURCE_SHA="$(sha256sum "$PACK" | cut -d' ' -f1)"

# Fail closed if the destination filesystem is low on space. Database and
# inbox normally share the VPS volume; never assume infinite RAW capacity.
FREE_KB="$(ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=15 \
  "magicsync@$HOST" 'df -Pk /var/lib/magicscore-sync/inbox' | awk 'NR==2 {print $4}')"
[[ "$FREE_KB" =~ ^[0-9]+$ ]] && (( FREE_KB >= 2097152 )) || {
  echo 'HISTORY_RAW=BLOCKED VPS filesystem below 2 GiB free (or unknown)' >&2
  exit 1
}

# Existing standard non-root transport. The shared inbox is never used
# concurrently by our source-host writers; the import service uses DB locks.
rsync -az --chmod=F640 \
  -e "ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=15" \
  "$PACK" "magicsync@$HOST:$REMOTE"
REMOTE_SHA="$(ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=15 \
  "magicsync@$HOST" "sha256sum '$REMOTE'" | awk '{print $1}')"
[[ "$REMOTE_SHA" == "$SOURCE_SHA" ]] || { echo 'HISTORY_RAW=BLOCKED remote SHA mismatch'; exit 1; }

IMPORT_LOG="$(ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=15 \
  "magicsync@$HOST" \
  'before=$(/usr/bin/stat -c "%y:%s:%i" /var/lib/magicscore-product-import/last-run.log 2>/dev/null || echo missing); before_sig=$(printf %s "$before" | /usr/bin/sha256sum | /usr/bin/cut -d" " -f1); started=$(/usr/bin/date +%s); sudo /usr/bin/systemctl start magicscore-product-import.service && test "$(/usr/bin/systemctl show magicscore-product-import.service -p Result --value)" = success && after=$(/usr/bin/stat -c "%y:%s:%i" /var/lib/magicscore-product-import/last-run.log) && after_sig=$(printf %s "$after" | /usr/bin/sha256sum | /usr/bin/cut -d" " -f1) && log_mtime=$(/usr/bin/stat -c %Y /var/lib/magicscore-product-import/last-run.log) && echo "CONTROL_REMOTE_LOG started=$started mtime=$log_mtime before=$before_sig after=$after_sig" && /usr/bin/cat /var/lib/magicscore-product-import/last-run.log')"
printf '%s\n' "$IMPORT_LOG" > "$WORK/import.log"
magicscore_verify_remote_ack "$IMPORT_LOG" \
  'PRODUCT_SYNC_ACK schema=5 kind=live_delta_v1 result=success' || {
  echo "HISTORY_RAW=BLOCKED no fresh import ACK; cursor unchanged"
  exit 1
}
"$PY" -B "$STATE_PY" ack --lane "$LANE" --state "$STATE" \
  --meta "$META" --packet "$PACK" --log "$WORK/import.log"
echo "HISTORY_RAW=VERIFIED lane=$LANE source_sha=$SOURCE_SHA"
