#!/usr/bin/env bash
# Local-only PFL First/Second: official RAW -> typed match -> product queue.
set -Eeuo pipefail
umask 077

ROOT="${MAGICSCORE_PFL_WORKTREE:-/data/projects/football_predictor}"
PY="${MAGICSCORE_PFL_PYTHON:-/data/projects/football_predictor/.venv/bin/python}"
OUTBOX="${MAGICSCORE_PFL_OUTBOX:-/data/projects/.magicscore-pfl-outbox}"
SEND="${MAGICSCORE_PFL_SEND:-0}"
BACKFILL="${MAGICSCORE_PFL_BACKFILL:-0}"
SEND_ONLY="${MAGICSCORE_PFL_SEND_ONLY:-0}"
TARGET="${MAGICSCORE_PFL_SYNC_TARGET:-magicsync@173.212.235.213}"
KEY="${MAGICSCORE_PFL_SYNC_KEY:-/home/karabass/.ssh/magicscore_product_sync}"
INBOX="${MAGICSCORE_PFL_REMOTE_INBOX:-/var/lib/magicscore-sync/inbox/product.json.gz}"
LOCK="${MAGICSCORE_PFL_LOCK:-/tmp/magicscore-pfl-postmatch-coverage.lock}"
SYNC_LOCK="/tmp/magicscore-product-sync.lock"

stop(){ printf 'PFL COVERAGE STOP: %s\n' "$*" >&2; exit 1; }
[[ -x "$PY" && -f "$ROOT/manage.py" && -r "$ROOT/.env" ]] \
  || stop "Missing project/venv/env"
[[ "$OUTBOX" == /* && "$OUTBOX" != "/" ]] || stop "Outbox must be absolute"
[[ "$SEND" == 0 || "$SEND" == 1 ]] || stop "SEND must be 0 or 1"
[[ "$BACKFILL" == 0 || "$BACKFILL" == 1 ]] || stop "BACKFILL must be 0 or 1"
[[ "$SEND_ONLY" == 0 || "$SEND_ONLY" == 1 ]] || stop "SEND_ONLY must be 0 or 1"
[[ "$BACKFILL" != 1 || "$SEND" == 1 ]] || stop "Backfill requires delivery enabled"
[[ "$SEND_ONLY" != 1 || "$BACKFILL" != 1 ]] || stop "Choose one mode"
[[ ! -L "$OUTBOX" ]] || stop "Symlink outbox forbidden"
mkdir -p -m 0700 "$OUTBOX"
[[ -d "$OUTBOX" && -w "$OUTBOX" ]] || stop "Outbox inaccessible"

exec 8>"$LOCK"
flock -n 8 || { echo "PFL COVERAGE: prior cycle active; skip"; exit 0; }

export MAGICSCORE_DEV_ENV="${MAGICSCORE_DEV_ENV:-$ROOT/.env}"
cd "$ROOT"
if [[ "$SEND" == 0 ]]; then
  "$PY" -B manage.py run_pfl_postmatch_coverage \
    --apply --max-matches 2 --league both --output-dir "$OUTBOX"
  echo "PFL COVERAGE: export-only, no VPS transfer (SEND=0)"
  exit 0
fi

[[ -r "$KEY" ]] || stop "Restricted Product Sync key missing"
command -v rsync >/dev/null || stop "rsync unavailable"
command -v ssh >/dev/null || stop "ssh unavailable"
[[ "$TARGET" == magicsync@* ]] || stop "Only magicsync restricted user is allowed"
[[ "$INBOX" == /var/lib/magicscore-sync/inbox/product.json.gz ]] \
  || stop "Unexpected VPS importer inbox"

deliver_pending(){
exec 9>"$SYNC_LOCK"
flock -w 120 9 || stop "Product Sync lock unavailable"
shopt -s nullglob
for payload in "$OUTBOX"/pfl-*.json.gz; do
  [[ -f "$payload" && ! -L "$payload" ]] || stop "Unsafe queued file"
  "$PY" -B - "$payload" <<'PY'
import os, sys
from dotenv import load_dotenv
load_dotenv(os.environ["MAGICSCORE_DEV_ENV"])
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from predictions.services.product_sync import read_product_payload
data = read_product_payload(sys.argv[1])
assert data["schema_version"] == 5 and data["kind"] == "live_delta_v1"
ids = {r["id"] for r in data["sections"]["football.Match"]["rows"]}
raw = [
    r for r in data["sections"]["football.RawMatchData"]["rows"]
    if r["provider"] == "pfl_official"
    and r["data_type"] in ("event", "lineups")
]
assert 1 <= len(ids) <= 2 and {r["match_id"] for r in raw} == ids
assert raw and all(
    r["data"]["_source"]["normalizer"] ==
    "verified_multisource_match_center_v1" for r in raw
)
print("PFL PRODUCT PAYLOAD: verified", sorted(ids), len(raw))
PY
  rsync -az --chmod=F640 -e \
    "ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10" \
    "$payload" "$TARGET:$INBOX"
  ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
    -o ConnectTimeout=10 "$TARGET" \
    'sudo /usr/bin/systemctl start magicscore-product-import.service'
  # The installer is a systemd oneshot. A failed import retains this file.
  printf '%s\t%s\n' "$(date -u +%FT%TZ)" "$(basename "$payload")" \
    >> "$OUTBOX/import-submitted.tsv"
  rm -- "$payload"
  echo "PFL COVERAGE: IMPORT COMPLETED $(basename "$payload")"
done
flock -u 9
}

# Import previously queued packs before generating more PFL HTTP traffic.
deliver_pending
if [[ "$SEND_ONLY" == 1 ]]; then
  echo "PFL COVERAGE: send-only complete; provider HTTP=0"
  exit 0
elif [[ "$BACKFILL" == 1 ]]; then
  # Explicit manual mode. The hourly service never sets this environment
  # flag and stays under its original 16/40 request safety budgets.
  "$PY" -B manage.py backfill_pfl_postmatch_protocols \
    --apply --output-dir "$OUTBOX" --max-fixtures 80 --max-http 120
else
  "$PY" -B manage.py run_pfl_postmatch_coverage \
    --apply --max-matches 2 --league both --output-dir "$OUTBOX"
fi
deliver_pending
echo "PFL COVERAGE: cycle complete"
