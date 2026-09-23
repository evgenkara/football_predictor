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
    --future-days 14 \
    --history-days 365

echo "=== TRANSFER ==="

rsync -az \
    --chmod=F640 \
    -e "ssh -i $SSH_KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
    "$TMP" \
    "$REMOTE_USER@$REMOTE_HOST:$REMOTE_FILE"

echo "=== IMPORT ==="

ssh \
    -i "$SSH_KEY" \
    -o BatchMode=yes \
    -o StrictHostKeyChecking=yes \
    "$REMOTE_USER@$REMOTE_HOST" \
    'sudo /usr/bin/systemctl start magicscore-product-import.service'

echo "=== PRODUCT SYNC COMPLETE ==="
