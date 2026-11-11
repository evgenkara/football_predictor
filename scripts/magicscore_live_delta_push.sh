#!/usr/bin/env bash
set -Eeuo pipefail
PROJECT=/data/projects/football_predictor
PYTHON="$PROJECT/.venv/bin/python"
REMOTE_HOST=173.212.235.213
REMOTE_USER=magicsync
SSH_KEY=/home/karabass/.ssh/magicscore_product_sync
REMOTE_FILE=/var/lib/magicscore-sync/inbox/product.json.gz
CHECKPOINT="$PROJECT/logs/magicscore_live_delta_checkpoint.txt"
RECEIPT="$PROJECT/artifacts/provider_product_delivery/live_delta_v1.receipt.json"
source "$PROJECT/scripts/control_delivery_ack.sh"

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
print(
    len(p['sections']['football.Match']['rows']),
    len(p['sections']['football.TournamentStandings']['rows']),
    sum(len(section.get('rows', ())) for section in p['sections'].values()),
)
PYCOUNT
)"
read -r COUNT TABLE_COUNT OBJECTS <<< "$COUNTS"

if (( COUNT > 0 || TABLE_COUNT > 0 )); then
    # Reuse existing product inbox and existing privileged import service.
    # Serializing BOTH local push scripts prevents old full snapshots
    # from being imported after newer deltas on this transport.
    rsync -az --chmod=F640 \
      -e "ssh -i $SSH_KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
      "$TMP" "$REMOTE_USER@$REMOTE_HOST:$REMOTE_FILE"
    # An accepted oneshot start is not proof that this exact payload was
    # imported. Require a freshly rewritten importer log and schema-5 ACK.
    IMPORT_LOG="$(ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
      "$REMOTE_USER@$REMOTE_HOST" \
      'before=$(/usr/bin/stat -c "%y:%s:%i" /var/lib/magicscore-product-import/last-run.log 2>/dev/null || echo missing); before_sig=$(printf %s "$before" | /usr/bin/sha256sum | /usr/bin/cut -d" " -f1); started=$(/usr/bin/date +%s); sudo /usr/bin/systemctl start magicscore-product-import.service && test "$(/usr/bin/systemctl show magicscore-product-import.service -p Result --value)" = success && after=$(/usr/bin/stat -c "%y:%s:%i" /var/lib/magicscore-product-import/last-run.log) && after_sig=$(printf %s "$after" | /usr/bin/sha256sum | /usr/bin/cut -d" " -f1) && log_mtime=$(/usr/bin/stat -c %Y /var/lib/magicscore-product-import/last-run.log) && echo "CONTROL_REMOTE_LOG started=$started mtime=$log_mtime before=$before_sig after=$after_sig" && /usr/bin/cat /var/lib/magicscore-product-import/last-run.log')" || {
        echo "LIVE DELTA: importer failed; checkpoint unchanged" >&2
        exit 1
    }
    magicscore_verify_remote_ack "$IMPORT_LOG" \
      'PRODUCT_SYNC_ACK schema=5 kind=live_delta_v1 result=success' || {
        echo "LIVE DELTA: current-invocation import ACK missing; checkpoint unchanged" >&2
        exit 1
    }
    # The receipt is written ONLY after the verified VPS importer ACK.
    SOURCE_SHA="$(sha256sum "$TMP" | awk '{print $1}')"
    "$PYTHON" - "$RECEIPT" "$SOURCE_SHA" "$OBJECTS" <<'PYACK'
import json
import os
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

target = Path(sys.argv[1])
sha = sys.argv[2]
objects = int(sys.argv[3])
assert len(sha) == 64 and all(ch in "0123456789abcdef" for ch in sha)
assert objects >= 0
now = datetime.now(timezone.utc).isoformat()
value = {
    "version": 1, "name": "live_delta",
    "last_success_at": now, "received_at": now,
    "schema": 5, "kind": "live_delta_v1",
    "run_id": str(uuid.uuid4()), "source_sha": sha,
    "objects": objects,
}
target.parent.mkdir(parents=True, exist_ok=True)
fd, temporary = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, separators=(",", ":"))
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, target)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
PYACK
    echo "LIVE DELTA: VPS ACK VERIFIED matches=$COUNT standings=$TABLE_COUNT objects=$OBJECTS"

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
