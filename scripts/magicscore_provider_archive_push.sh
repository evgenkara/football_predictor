#!/usr/bin/env bash
# Incrementally ship complete native provider JSON via EXISTING Product Sync
# transport and the EXISTING magicscore-product-import.service on VPS.
# No external provider HTTP, no extra remote SSH privileges. Disabled by default.
set -Eeuo pipefail
umask 077

BASE=/data/projects/football_predictor
WT="${MAGICSCORE_PROVIDER_DELIVERY_WT:-/data/projects/football_predictor_delivery}"
PY="$BASE/.venv/bin/python"
KEY=/home/karabass/.ssh/magicscore_product_sync
HOST=173.212.235.213
REMOTE=/var/lib/magicscore-sync/inbox/product.json.gz
LOCK=/tmp/magicscore-product-sync.lock
CURSOR_FILE="$BASE/artifacts/provider_product_delivery/v1.cursor"

if [[ "${MAGICSCORE_PROVIDER_DELIVERY_V1:-0}" != 1 ]]; then
    echo "PROVIDER DELIVERY: disabled until schema-v6 VPS importer is installed"
    exit 0
fi

test -x "$PY"
test -r "$KEY"
test -f "$WT/.env"
test "$(git -C "$WT" rev-parse HEAD)" = \
     "$(git -C "$WT" rev-parse origin/main)"
test -z "$(git -C "$WT" status --porcelain --untracked-files=no)"

exec 9>"$LOCK"
if ! flock -n 9; then
    echo "PROVIDER DELIVERY: another product import owns the lock; retry next cycle"
    exit 0
fi

cursor=0
if [[ -f "$CURSOR_FILE" ]]; then
    cursor="$(cat "$CURSOR_FILE")"
fi
[[ "$cursor" =~ ^(0|[1-9][0-9]*)$ ]] || {
    echo "PROVIDER DELIVERY: invalid cursor file" >&2
    exit 1
}

# A single 300-row package every ten minutes cannot catch up with the
# already accumulated source observations. Drain up to 100 SMALL packages
# under the SAME Product Sync lock, with a strict 240-second deadline.
# No extra provider API requests are made.
MAX_BATCHES="${MAGICSCORE_PROVIDER_DELIVERY_BATCHES_PER_RUN:-100}"
[[ "$MAX_BATCHES" =~ ^[1-9][0-9]*$ ]] && (( MAX_BATCHES <= 100 )) || {
    echo "PROVIDER DELIVERY: batches-per-run must be 1..100" >&2
    exit 2
}
DEADLINE=$((SECONDS + 240))
tmp="$(mktemp /tmp/magicscore-provider-product.XXXXXX.json.gz)"
trap 'rm -f "$tmp"' EXIT
cd "$WT"

mkdir -p "$(dirname "$CURSOR_FILE")"
start_cursor="$cursor"
committed=0

for ((batch=1; batch<=MAX_BATCHES; batch++)); do
    if (( SECONDS >= DEADLINE )); then
        echo "PROVIDER DELIVERY: stopping at 240s safety window"
        break
    fi

    "$PY" -B manage.py export_magicscore_provider_delta \
        --output "$tmp" --after-id "$cursor"

    # Validate the exported cursor before transporting; this does NOT commit it.
    next="$("$PY" - "$tmp" "$cursor" <<'PY'
import gzip
import json
import sys

with gzip.open(sys.argv[1], "rt", encoding="utf-8") as stream:
    payload = json.load(stream)
assert payload["schema_version"] == 6
assert payload["kind"] == "provider_archive_delta_v1"
assert set(payload["sections"]) == {"provider_data.ProductEntity"}
page = payload["sections"]["provider_data.ProductEntity"]
assert page["after_id"] == int(sys.argv[2])
assert isinstance(page["through_id"], int)
assert page["through_id"] >= page["after_id"]
assert len(page["rows"]) <= 300
skipped = page.get("skipped_count", 0)
assert type(skipped) is int and 0 <= skipped <= 300
assert len(page["rows"]) + skipped <= 300
if page["rows"]:
    assert page["through_id"] > page["after_id"]
    assert page["rows"][-1]["source_observation_id"] <= page["through_id"]
    if skipped == 0:
        assert page["rows"][-1]["source_observation_id"] == page["through_id"]
elif skipped:
    # An all-historical page carries no JSON but must still get a
    # successful remote acknowledgement before the local cursor advances.
    assert page["through_id"] > page["after_id"]
else:
    assert page["through_id"] == page["after_id"]
print(page["through_id"])
PY
)"

    if [[ "$next" == "$cursor" ]]; then
        echo "PROVIDER DELIVERY: caught up at cursor=$cursor"
        break
    fi

    rsync -az --chmod=F640 \
        -e "ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
        "$tmp" "magicsync@$HOST:$REMOTE"

    # Each remote import MUST succeed before the next batch and next cursor.
    ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
        "magicsync@$HOST" \
        'sudo /usr/bin/systemctl start magicscore-product-import.service'

    pointer="$(mktemp "${CURSOR_FILE}.XXXXXX")"
    printf '%s\n' "$next" > "$pointer"
    chmod 600 "$pointer"
    mv -f "$pointer" "$CURSOR_FILE"
    cursor="$next"
    committed=$((committed + 1))
    echo "PROVIDER DELIVERY: batch=$batch committed cursor=$cursor"
done

echo "PROVIDER DELIVERY: $committed batch(es); cursor $start_cursor -> $cursor"
