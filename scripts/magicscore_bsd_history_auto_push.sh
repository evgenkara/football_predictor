#!/usr/bin/env bash
# M1: offline historical BSD schema-v5 delivery, incremental and ACK-gated.
# Disabled until the guarded importer is deployed on VPS.
set -Eeuo pipefail
umask 077

BASE=/data/projects/football_predictor
WT="${MAGICSCORE_BSD_M1_DELIVERY_WT:-/data/projects/football_predictor}"
PY="$BASE/.venv/bin/python"
KEY=/home/karabass/.ssh/magicscore_product_sync
HOST=173.212.235.213
REMOTE="magicsync@$HOST"
INBOX=/var/lib/magicscore-sync/inbox/product.json.gz
STATE="$BASE/artifacts/bsd_m1_history_delivery"
LIMIT=100
MAX_BATCHES="${MAGICSCORE_BSD_M1_DELIVERY_BATCHES_PER_STREAM:-5}"

if [[ "${MAGICSCORE_BSD_M1_DELIVERY_ENABLE:-0}" != 1 ]]; then
    echo "M1 BSD DELIVERY: opt-in not enabled"
    exit 0
fi
[[ "$MAX_BATCHES" =~ ^[1-9][0-9]*$ ]] && (( MAX_BATCHES <= 20 )) || exit 2
test -x "$PY"
test -r "$KEY"
test -r "$WT/.env"
test "$(git -C "$WT" branch --show-current)" = main
git -C "$WT" merge-base --is-ancestor origin/main HEAD
# Runtime cursors and prospective state are expected to change between timer
# invocations.  Fail closed on tracked code/config changes, not artifacts.
# Ignore only the unrelated, in-progress odds collector source. Never
# reset or stash it. Keep all other tracked non-artifact changes fail-closed.
test -z "$(git -C "$WT" status --porcelain --untracked-files=no -- . ':(exclude)artifacts/**' ':(exclude)data_collector/management/commands/collect_api_football_odds.py')"

# ALL Product Sync client senders must take the same local lock.
exec 9>/tmp/magicscore-product-sync.lock
flock -n 9 || { echo "M1 BSD DELIVERY: shared product lock busy"; exit 0; }
mkdir -p "$STATE"
cd "$WT"
TMP="$(mktemp /tmp/magicscore-m1-bsd.XXXXXX.json.gz)"
trap 'rm -f "$TMP"' EXIT
DEADLINE=$((SECONDS + 180))
TOTAL=0

json_field() {
    "$PY" - "$1" "$2" <<'PY'
import json, sys
line, key = sys.argv[1:]
data = json.loads(line.split(": ", 1)[1])
value = data[key]
if type(value) is not int or value < 0:
    raise SystemExit("M1 invalid cursor/count")
print(value)
PY
}

commit_cursor() {
    local file="$1" value="$2" tmp
    tmp="$(mktemp "$file.XXXXXX")"
    printf '%s\n' "$value" > "$tmp"
    chmod 600 "$tmp"
    mv -f "$tmp" "$file"
}

for stream in archive legacy; do
    CURSOR_FILE="$STATE/$stream.cursor"
    CURSOR=0
    [[ ! -s "$CURSOR_FILE" ]] || CURSOR="$(cat "$CURSOR_FILE")"
    [[ "$CURSOR" =~ ^(0|[1-9][0-9]*)$ ]] || exit 2
    for ((i=0; i<MAX_BATCHES && SECONDS<DEADLINE; i++)); do
        rm -f "$TMP"
        if [[ "$stream" == archive ]]; then
            cmd=export_verified_bsd_history
        else
            cmd=export_existing_verified_bsd_history
        fi
        preview="$("$PY" -B manage.py "$cmd" --days 365 --limit "$LIMIT" --after-match-id "$CURSOR")"
        selected="$(json_field "$preview" selected_matches)"
        next="$(json_field "$preview" next_after_match_id)"
        if (( selected == 0 )); then
            # After reaching the tail, rescan earlier IDs only once a day.
            # Arriving archive receipts for an old fixture won't be lost.
            if [[ -f "$CURSOR_FILE" ]] && (( $(date +%s) - $(stat -c %Y "$CURSOR_FILE") > 86400 )); then
                commit_cursor "$CURSOR_FILE" 0
            fi
            echo "M1 BSD DELIVERY: $stream at end of current backlog (cursor=$CURSOR)"
            break
        fi
        (( next > CURSOR )) || { echo "M1 BSD DELIVERY: bad pagination" >&2; exit 1; }
        if [[ "$stream" == legacy ]]; then
            verified="$(json_field "$preview" verified_raw)"
            if (( verified == 0 )); then
                commit_cursor "$CURSOR_FILE" "$next"
                CURSOR="$next"
                echo "M1 BSD DELIVERY: legacy nothing publishable; cursor=$CURSOR"
                continue
            fi
        fi
        ARGS=(--days 365 --limit "$LIMIT" --after-match-id "$CURSOR" --apply --output "$TMP")
        if [[ "$stream" == archive ]]; then
            ARGS+=(--skip-empty)
        fi
        report="$("$PY" -B manage.py "$cmd" "${ARGS[@]}")"
        emitted="$(json_field "$report" exported_raw)"
        apply_next="$(json_field "$report" next_after_match_id)"
        (( apply_next == next )) || { echo "M1 BSD DELIVERY: selection changed; retry" >&2; exit 1; }
        if (( emitted == 0 )); then
            commit_cursor "$CURSOR_FILE" "$next"
            CURSOR="$next"
            echo "M1 BSD DELIVERY: $stream no eligible facts; cursor=$CURSOR"
            continue
        fi
        test -s "$TMP"
        "$PY" - "$TMP" "$emitted" <<'PY'
import gzip, json, sys
with gzip.open(sys.argv[1], "rt") as f:
    p = json.load(f)
assert p["schema_version"] == 5 and p["kind"] == "live_delta_v1"
raw = p["sections"]["football.RawMatchData"]["rows"]
assert len(raw) == int(sys.argv[2])
assert 1 <= len(raw) <= 200
assert all(r["provider"] == "bsd_football"
           and r["data_type"] in ("statistics", "lineups")
           and r["data"]["_source"]["provider"] == "bsd_football"
           and r["data"]["_source"]["normalizer"]
               == "verified_multisource_match_center_v1" for r in raw)
PY
        rsync -az --chmod=F640 -e \
            "ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
            "$TMP" "$REMOTE:$INBOX"
        # Dedicated remote create-only service, NOT ordinary mutable import.
        # A failed service returns nonzero, so this cursor is NOT committed.
        ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
            "$REMOTE" 'sudo /usr/bin/systemctl start magicscore-m1-bsd-import.service'
        commit_cursor "$CURSOR_FILE" "$next"
        CURSOR="$next"
        TOTAL=$((TOTAL + emitted))
        echo "M1 BSD DELIVERY: ACK stream=$stream batch=$((i+1)) facts=$emitted cursor=$CURSOR"
    done
done
echo "M1 BSD DELIVERY: ACKNOWLEDGED FACTS=$TOTAL, provider HTTP=0"
