#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="$PROJECT/.venv/bin/python"

REMOTE_HOST="173.212.235.213"
REMOTE_USER="magicsync"
SSH_KEY="/home/karabass/.ssh/magicscore_product_sync"

REMOTE_DIR="/var/lib/magicscore-sync/inbox"
REMOTE_FILE="$REMOTE_DIR/product.json.gz"

LOCK_FILE="/tmp/magicscore-product-sync.lock"
FUTURE_DAYS="${MAGICSCORE_PRODUCT_SYNC_FUTURE_DAYS:-14}"

if ! [[ "$FUTURE_DAYS" =~ ^[0-9]+$ ]] \
    || (( FUTURE_DAYS < 14 || FUTURE_DAYS > 60 )); then
    echo "MAGICSCORE_PRODUCT_SYNC_FUTURE_DAYS must be an integer from 14 to 60." >&2
    exit 2
fi

exec 9>"$LOCK_FILE"

if ! flock -n 9; then
    echo "Product sync already running; skip."
    exit 0
fi

TMP="$(mktemp /tmp/magicscore-product.XXXXXX.json.gz)"

cleanup() {
    rm -f "$TMP"
}

trap cleanup EXIT

cd "$PROJECT"

echo "=== EXPORT ==="

"$PYTHON" manage.py export_magicscore_product \
    --output "$TMP" \
    --past-days 3 \
    --future-days "$FUTURE_DAYS" \
    --future-calendar-timezone Europe/Kyiv

"$PYTHON" - "$TMP" <<'PY'
import gzip, json, sys
with gzip.open(sys.argv[1], "rt", encoding="utf-8") as stream:
    payload = json.load(stream)
assert payload.get("schema_version") == 7
assert "predictions.ApiFootballPredictionSnapshot" in payload["sections"]
assert "predictions.ApiFootballInjurySnapshot" in payload["sections"]
PY

echo "=== TRANSFER ==="

rsync -az \
    --chmod=F640 \
    -e "ssh -i $SSH_KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
    "$TMP" \
    "$REMOTE_USER@$REMOTE_HOST:$REMOTE_FILE"

echo "=== IMPORT ==="

IMPORT_LOG="$(ssh \
    -i "$SSH_KEY" \
    -o BatchMode=yes \
    -o StrictHostKeyChecking=yes \
    "$REMOTE_USER@$REMOTE_HOST" \
    'sudo /usr/bin/systemctl start magicscore-product-import.service && test "$(/usr/bin/systemctl show magicscore-product-import.service -p Result --value)" = success && invocation="$(/usr/bin/systemctl show magicscore-product-import.service -p InvocationID --value)" && /usr/bin/journalctl "_SYSTEMD_INVOCATION_ID=$invocation" -o cat --no-pager')"

grep -Eq '^PREMATCH_T48_ACK schema=7 predictions=[0-9]+ injuries=[0-9]+ result=success$' \
    <<<"$IMPORT_LOG" || {
    echo "Missing current-invocation prematch v7 ACK" >&2
    exit 1
}
grep -E '^PREMATCH_T48_ACK ' <<<"$IMPORT_LOG"
echo "PRODUCT_SYNC_ACK importer=magicscore-product-import.service schema=7 result=success"
