#!/usr/bin/env bash
set -Eeuo pipefail
PROJECT=/data/projects/football_predictor
PYTHON="$PROJECT/.venv/bin/python"
REMOTE_HOST=173.212.235.213
REMOTE_USER=magicsync
SSH_KEY=/home/karabass/.ssh/magicscore_product_sync
REMOTE_FILE=/var/lib/magicscore-sync/inbox/product.json.gz
CHECKPOINT="$PROJECT/logs/magicscore_live_delta_checkpoint.txt"

# SAME lock as the existing full Product Sync: one shared remote inbox,
# never two senders or importer starts concurrently from this host.
exec 9>/tmp/magicscore-product-sync.lock
if ! flock -n 9; then
    echo "LIVE DELTA: full product sync in progress; retry next cycle"
    exit 0
fi
cd "$PROJECT"

STAMP="$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)"
if [[ -s "$CHECKPOINT" ]]; then
    SINCE="$(cat "$CHECKPOINT")"
else
    SINCE="$(date -u -d '30 minutes ago' +%Y-%m-%dT%H:%M:%S.%NZ)"
fi

TMP="$(mktemp /tmp/magicscore-live-delta.XXXXXX.json.gz)"
trap 'rm -f "$TMP"' EXIT
ARGS=(--output "$TMP" --since "$SINCE" --past-hours 12 --future-hours 6)
if [[ -n "${MAGICSCORE_LIVE_DELTA_MATCH_IDS:-}" ]]; then
    if ! [[ "$MAGICSCORE_LIVE_DELTA_MATCH_IDS" =~ ^[0-9]+(,[0-9]+)*$ ]]; then
        echo "LIVE DELTA: invalid manual match IDs" >&2
        exit 2
    fi
    ARGS+=(--match-ids "$MAGICSCORE_LIVE_DELTA_MATCH_IDS")
fi

"$PYTHON" manage.py export_magicscore_live_delta "${ARGS[@]}"
COUNTS="$("$PYTHON" - "$TMP" <<'PYCOUNT'
import gzip, json, sys
with gzip.open(sys.argv[1], 'rt', encoding='utf-8') as f:
    p = json.load(f)
if p.get('kind') != 'live_delta_v1':
    raise SystemExit('LIVE DELTA: bad kind')
print(len(p['sections']['football.Match']['rows']),
      len(p['sections']['football.TournamentStandings']['rows']))
PYCOUNT
)"
read -r COUNT TABLE_COUNT <<< "$COUNTS"

if (( COUNT > 0 || TABLE_COUNT > 0 )); then
    # Reuse existing product inbox and existing privileged import service.
    # Serializing BOTH local push scripts prevents old full snapshots
    # from being imported after newer deltas on this transport.
    rsync -az --chmod=F640 \
      -e "ssh -i $SSH_KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
      "$TMP" "$REMOTE_USER@$REMOTE_HOST:$REMOTE_FILE"
    ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
      "$REMOTE_USER@$REMOTE_HOST" \
      'sudo /usr/bin/systemctl start magicscore-product-import.service'
    echo "LIVE DELTA: imported $COUNT matches"
    echo "STANDINGS DELTA: imported $TABLE_COUNT tables"
else
    echo "LIVE DELTA: no changed matches"
fi

# Manual repair does not advance regular LIVE watermark.
if [[ -z "${MAGICSCORE_LIVE_DELTA_MATCH_IDS:-}" ]]; then
    "$PYTHON" - "$CHECKPOINT" "$STAMP" <<'PYSTATE'
import os, sys
from pathlib import Path
path = Path(sys.argv[1])
path.parent.mkdir(parents=True, exist_ok=True)
tmp = path.with_name(path.name + '.tmp')
with tmp.open('w') as handle:
    handle.write(sys.argv[2] + '\n')
    handle.flush()
    os.fsync(handle.fileno())
os.replace(tmp, path)
PYSTATE
fi
