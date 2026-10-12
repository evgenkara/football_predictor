#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT="/data/projects/football_predictor"
PYTHON="$PROJECT/.venv/bin/python"

REMOTE_HOST="173.212.235.213"
REMOTE_USER="magicsync"
SSH_KEY="/home/karabass/.ssh/magicscore_product_sync"

REMOTE_DIR="/var/lib/magicscore-sync/inbox"
REMOTE_FILE="$REMOTE_DIR/product_context.json.gz"

# Shared with the fast product push so their remote imports cannot overlap
# when both are run by this host's systemd timers.
LOCK_FILE="/tmp/magicscore-product-sync.lock"

if [[ -z "${MAGICSCORE_CONTEXT_IMPORT_SERVICE:-}" ]]; then
    echo "MAGICSCORE_CONTEXT_IMPORT_SERVICE is not configured."
    exit 1
fi

if [[ ! "$MAGICSCORE_CONTEXT_IMPORT_SERVICE" =~ ^[A-Za-z0-9_.@-]+$ ]]; then
    echo "MAGICSCORE_CONTEXT_IMPORT_SERVICE is not a valid systemd unit name."
    exit 1
fi

exec 9>"$LOCK_FILE"

if ! flock -n 9; then
    echo "Product sync already running; skip context sync."
    exit 0
fi

TMP="$(mktemp /tmp/magicscore-product-context.XXXXXX.json.gz)"

cleanup() {
    rm -f "$TMP"
}

trap cleanup EXIT

cd "$PROJECT"

echo "=== CONTEXT EXPORT ==="

"$PYTHON" manage.py export_magicscore_product_context \
    --output "$TMP" \
    --past-days 3 \
    --future-days 14 \
    --history-days 365 \
    --h2h-limit 5

echo "=== CONTEXT TRANSFER ==="

rsync -az \
    --chmod=F640 \
    -e "ssh -i $SSH_KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
    "$TMP" \
    "$REMOTE_USER@$REMOTE_HOST:$REMOTE_FILE"

echo "=== CONTEXT IMPORT ==="

ssh \
    -i "$SSH_KEY" \
    -o BatchMode=yes \
    -o StrictHostKeyChecking=yes \
    "$REMOTE_USER@$REMOTE_HOST" \
    "sudo /usr/bin/systemctl start $MAGICSCORE_CONTEXT_IMPORT_SERVICE"

echo "=== PRODUCT CONTEXT SYNC COMPLETE ==="
